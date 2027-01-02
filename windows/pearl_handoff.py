"""Authenticated loopback-only handoff between local AI (Strata) and mining."""
import base64
import hmac
import ipaddress
import json
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
import urllib.request

from pearl_common import app_dir, data_dir, load_json, log_event
from pearl_gpu import query_os_processes

TASK = "StrataGlimmerServe"
AI_REASON = "handed over to AI (Strata)"


def token_path():
    return os.path.join(data_dir(), "ai-handoff.token")


def run(args, timeout=20, check=False):
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    r = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout,
                       stdin=subprocess.DEVNULL, creationflags=flags)
    if check and r.returncode != 0:
        raise RuntimeError(f"{os.path.basename(args[0])} failed: {(r.stderr or r.stdout or '').strip()[:300]}")
    return r


def powershell(script, timeout=25):
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    return run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-EncodedCommand", encoded], timeout=timeout, check=True).stdout


def ensure_token(conf=None):
    """Create the local secret in a file restricted to SYSTEM, Administrators and XOpla."""
    conf = conf or {}
    path = token_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    token = ""
    try:
        with open(path, encoding="utf-8") as f:
            token = f.read().strip()
    except FileNotFoundError:
        pass
    if len(token) < 32:
        token = secrets.token_urlsafe(32)

    fd, tmp = tempfile.mkstemp(prefix=".ai-handoff-", dir=os.path.dirname(path))
    try:
        os.close(fd)
        if os.name == "nt":
            user = str(conf.get("AI_HANDOFF_USER") or "XOpla").strip()
            computer = os.environ.get("COMPUTERNAME") or "TESTBENCH"
            account = user if ("\\" in user or "@" in user) else f"{computer}\\{user}"
            run(["icacls", tmp, "/inheritance:r", "/grant:r",
                 "*S-1-5-18:(F)", "*S-1-5-32-544:(F)", f"{account}:(R)"], check=True)
        else:
            os.chmod(tmp, 0o600)
        # The secret is written only after the file permissions are restricted.
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(token + "\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return token


CLI_CMD = (
    "@echo off\r\n"
    "powershell.exe -NoProfile -ExecutionPolicy Bypass -File \"%~dp0pearl-ai.ps1\" %*\r\n"
    "exit /b %ERRORLEVEL%\r\n"
)


def ensure_cli():
    """The previous updater copies .ps1 but not .cmd files, so create the wrapper here."""
    path = os.path.join(app_dir(), "pearl-ai.cmd")
    with open(path, "wb") as f:
        f.write(CLI_CMD.encode("ascii"))


def is_loopback(address):
    try:
        ip = ipaddress.ip_address(str(address).split("%")[0])
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        return ip.is_loopback
    except ValueError:
        return False


def authorize(handler):
    if not is_loopback(handler.client_address[0]):
        return 403, {"error": "AI handoff API accepts loopback connections only"}
    if handler.headers.get("Origin"):
        return 403, {"error": "browser-origin requests are not allowed"}
    try:
        with open(token_path(), encoding="utf-8") as f:
            expected = f.read().strip()
    except OSError:
        expected = ""
    auth = handler.headers.get("Authorization") or ""
    given = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not expected or not given or not hmac.compare_digest(given.encode(), expected.encode()):
        return 401, {"error": "missing or invalid local AI handoff token"}
    return None


def strata_port(conf):
    return int(conf.get("STRATA_PORT") or 8095)


def health(conf):
    port = strata_port(conf)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/health", timeout=3) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
            return r.status == 200 and isinstance(d, dict) and d.get("loaded") is True
    except Exception:
        return False


def select_strata_processes(procs, port):
    """Select Strata engines and their controllers; never select Hermes or unrelated Python."""
    by_pid = {int(p["pid"]): p for p in procs}

    def controller(p):
        cmd = str(p.get("cmd") or "").lower()
        return ("strata.py" in cmd and re.search(r"\b(launch|serve|server)\b", cmd) is not None)

    selected = set()
    for pid, p in by_pid.items():
        name = str(p.get("name") or "").lower()
        if name == "strata-glimmer.exe" or (name.startswith("strata-") and name.endswith(".exe")):
            selected.add(pid)
        elif name in ("python.exe", "pythonw.exe", "python") and controller(p):
            selected.add(pid)

    # Include the listener owning Strata's API port only if it belongs to the same process tree.
    for pid, p in list(by_pid.items()):
        if not p.get("listener") or str(p.get("name") or "").lower() not in ("python.exe", "pythonw.exe"):
            continue
        related = False
        for s in list(selected):
            for start, goal in ((s, pid), (pid, s)):
                cur = start
                seen = set()
                while cur in by_pid and cur not in seen:
                    if cur == goal:
                        related = True
                        break
                    seen.add(cur)
                    cur = int(by_pid[cur].get("ppid") or 0)
        if related:
            selected.add(pid)

    # Climb to parent controllers, stopping at anything that is not identified as Strata.
    for pid in list(selected):
        parent = int(by_pid[pid].get("ppid") or 0)
        seen = {pid}
        while parent in by_pid and parent not in seen:
            p = by_pid[parent]
            if p.get("name", "").lower() in ("python.exe", "pythonw.exe") and (controller(p) or parent in selected):
                selected.add(parent)
                seen.add(parent)
                parent = int(p.get("ppid") or 0)
            else:
                break
    return [by_pid[p] for p in sorted(selected)]


def list_strata(port):
    script = (
        "$ErrorActionPreference='Stop'; "
        f"$owners=@(Get-NetTCPConnection -State Listen -LocalPort {int(port)} -ErrorAction SilentlyContinue | ForEach-Object {{ [int]$_.OwningProcess }}); "
        "$items=@(Get-CimInstance Win32_Process | ForEach-Object { "
        "$c=[string]$_.CommandLine; "
        "$strata=if($c -match '(?i)strata\\.py'){ 'strata.py launch' }else{ '' }; "
        "[pscustomobject]@{pid=[int]$_.ProcessId;ppid=[int]$_.ParentProcessId;name=[string]$_.Name;cmd=$strata;listener=($owners -contains [int]$_.ProcessId)} "
        "}); ConvertTo-Json -InputObject $items -Compress"
    )
    data = json.loads(powershell(script).strip() or "[]")
    if isinstance(data, dict):
        data = [data]
    return select_strata_processes(data, port)


def task(*args, check=True):
    if args[0] == "run":
        return run(["schtasks", "/Run", "/TN", TASK], check=check)
    if args[0] == "end":
        return run(["schtasks", "/End", "/TN", TASK], check=check)
    if args[0] in ("enable", "disable"):
        return run(["schtasks", "/" + "Change", "/TN", TASK, "/" + args[0].upper()], check=check)
    raise ValueError(args)


class Handoff:
    def __init__(self, agent):
        self.a = agent
        self.lock = threading.Lock()

    def mode(self):
        return self.a.rt.get("handoff_mode") or "auto"

    def set_mode(self, mode):
        with self.a.lock:
            self.a.rt["handoff_mode"] = mode
        self.a.save_runtime()

    def status(self):
        a = self.a
        ai = dict(a.ai_status or {})
        serving = health(a.conf())
        return {
            "ok": True,
            "mode": self.mode(),
            "model_loaded": bool(serving or ai.get("active")),
            "model_serving": serving,
            "mining": a.miner.is_running(),
            "paused": bool(a.miner.paused),
            "pause_reason": a.miner.pause_reason if a.miner.paused else None,
            "total_vram_mb": ai.get("total_vram_mb"),
            "non_miner_vram_mb": ai.get("non_miner_vram_mb"),
        }

    def to_mine(self):
        a = self.a
        port = strata_port(a.conf())
        # StrataGlimmerServe repeats every 3 minutes; disable it while mining so it
        # cannot reload the model. The AI handoff enables it again.
        task("disable")
        try:
            task("end", check=False)
            for attempt in range(3):
                procs = list_strata(port)
                if not procs:
                    break
                pids = {int(p["pid"]) for p in procs}
                roots = [p for p in procs if int(p.get("ppid") or 0) not in pids]
                for p in roots:
                    run(["taskkill", "/PID", str(int(p["pid"])), "/T", "/F"], check=False)
                deadline = time.time() + 8
                while time.time() < deadline:
                    time.sleep(1)
                    if not list_strata(port):
                        break
                if not list_strata(port):
                    break
            remaining = list_strata(port)
            if remaining:
                raise RuntimeError("Strata did not stop: " + ", ".join(f"{p['name']} ({p['pid']})" for p in remaining))
            # Wait briefly for the driver to release GPU memory.
            deadline = time.time() + 15
            while time.time() < deadline:
                from pearl_gpu import detect_ai_gpu_usage
                ai = detect_ai_gpu_usage(a.conf(), miner_running=a.miner.is_running())
                if not ai["active"]:
                    break
                time.sleep(1)
        except Exception:
            # If stopping failed, restore the Strata watchdog.
            try:
                task("enable")
            except Exception:
                pass
            raise

        with a.policy_lock:
            with a.lock:
                a.rt.setdefault("gpu_sharing", {})["manual_pause"] = False
            self.set_mode("mine")
            a.miner.desired_running = True
            from pearl_gpu import detect_ai_gpu_usage
            ai = detect_ai_gpu_usage(a.conf(), miner_running=a.miner.is_running())
            a.ai_status = ai
            if ai["active"]:
                a.ai_last_seen = time.time()
                names = ", ".join(ai["summary"][:3]) or "local AI"
                a.miner.set_paused(True, f"AI model loaded: {names}")
            else:
                a.ai_last_seen = 0
                if not a.run_miner:
                    a.miner.paused = False
                    a.miner.pause_reason = ""
                elif a.miner.paused:
                    a.miner.set_paused(False)
                elif not a.miner.is_running():
                    a.miner.start()
        log_event("handoff", "Strata stopped; handed GPU to mining")
        st = self.status()
        if st["paused"] or not (st["mining"] or not a.run_miner):
            st["ok"] = False
            st["error"] = st["pause_reason"] or a.miner.last_error or "miner did not start"
            return 409, st
        return 200, st

    def to_ai(self):
        a = self.a
        with a.policy_lock:
            self.set_mode("ai")
            with a.miner.lock:
                a.miner.set_paused(True, AI_REASON)
                if a.miner.is_running():
                    a.miner.stop(reset_gpu_clocks=True)
                a.miner.pause_reason = AI_REASON
        # Give the driver a moment to release the miner's memory.
        time.sleep(1)
        task("enable")
        if not health(a.conf()):
            if not list_strata(strata_port(a.conf())):
                task("run")
            else:
                # Engine may already be loading; the scheduled task is idempotent.
                task("run", check=False)
        log_event("handoff", "miner stopped; handed GPU to AI")
        try:
            timeout = max(10, int(a.conf().get("STRATA_START_TIMEOUT_SECONDS") or 180))
        except ValueError:
            timeout = 180
        deadline = time.time() + timeout
        while True:
            if health(a.conf()):
                with a.policy_lock:
                    a._apply_gpu_sharing_policy()
                st = self.status()
                st["ready"] = True
                return 200, st
            if time.time() >= deadline:
                st = self.status()
                st.update({"ok": False, "ready": False,
                           "error": f"Strata did not become ready on port {strata_port(a.conf())} within {timeout} seconds; mining remains paused"})
                return 504, st
            time.sleep(2)

    def request(self, action):
        if action == "status":
            return 200, self.status()
        if not self.lock.acquire(blocking=False):
            return 409, {"ok": False, "error": "another AI handoff is in progress"}
        try:
            if os.name != "nt":
                return 400, {"ok": False, "error": "AI handoff requires Windows"}
            return self.to_mine() if action == "mine" else self.to_ai()
        except Exception as e:
            log_event("handoff-err", f"{action}: {e}")
            return 500, {"ok": False, "error": str(e)}
        finally:
            self.lock.release()
