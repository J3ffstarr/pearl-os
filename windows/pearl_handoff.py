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

from pearl_common import app_dir, data_dir, load_json, log_event, state_dir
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


PREFIX = "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
COM = (
    PREFIX
    + "$svc=New-Object -ComObject Schedule.Service; $svc.Connect(); "
    + "$folder=$svc.GetFolder([string][char]92); "
    + f"$t=$folder.GetTask('{TASK}'); "
)


def mining_flag_path():
    return os.path.join(state_dir(), "mining.flag")


def write_mining_flag(active):
    path = mining_flag_path()
    if active:
        with open(path, "w", encoding="utf-8") as f:
            f.write("mine\n")
    else:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def account_name():
    try:
        if os.name == "nt":
            import ctypes
            size = ctypes.c_ulong(256)
            buf = ctypes.create_unicode_buffer(size.value)
            if ctypes.windll.advapi32.GetUserNameW(buf, ctypes.byref(size)):
                return buf.value
    except Exception:
        pass
    return os.environ.get("USERNAME") or "unknown"


def clean_error(text):
    text = str(text)
    if "CLIXML" in text:
        import html
        parts = re.findall(r'<S S="Error">(.*?)</S>', text, flags=re.S)
        if parts:
            text = " ".join(html.unescape(x).replace("_x000D_", " ").replace("_x000A_", " ") for x in parts)
    return " ".join(text.split())


def error_text(e):
    return clean_error(e)[:220]



def task(action, check=True):
    """Control the existing task without changing its XOpla principal."""
    if action == "disable":
        raise ValueError("StrataGlimmerServe must remain enabled; use the mining flag")
    if action == "enable":
        script = COM + (
            "if(-not $t.Enabled){$t.Enabled=$true}; "
            "if(-not $t.Enabled){throw 'StrataGlimmerServe is still disabled'}"
        )
    elif action == "run":
        script = COM + (
            "if(-not $t.Enabled){$t.Enabled=$true}; "
            "if(-not $t.Enabled){throw 'StrataGlimmerServe is still disabled'}; "
            "$null=$t.Run($null)"
        )
    elif action == "end":
        script = COM + "$t.Stop(0)"
    elif action == "fallback":
        script = PREFIX + (
            f"$name='{TASK}'; $path=[string][char]92; "
            "$t=Get-ScheduledTask -TaskName $name -TaskPath $path -ErrorAction Stop; "
            "if([string]$t.State -eq 'Disabled'){"
            "Enable-ScheduledTask -TaskName $name -TaskPath $path -ErrorAction Stop | Out-Null}; "
            f"Start-ScheduledTask -TaskName '{TASK}' -TaskPath $path -ErrorAction Stop | Out-Null"
        )
    elif action == "fallback-enable":
        script = PREFIX + (
            f"$name='{TASK}'; $path=[string][char]92; "
            "$t=Get-ScheduledTask -TaskName $name -TaskPath $path -ErrorAction Stop; "
            "if([string]$t.State -eq 'Disabled'){"
            "Enable-ScheduledTask -TaskName $name -TaskPath $path -ErrorAction Stop | Out-Null}"
        )
    elif action == "user-fallback":
        # Last resort: use a separate on-demand task with the original action and
        # the original user principal, so Strata still starts in XOpla's profile.
        script = COM + r"""
$def=$svc.NewTask(0)
$def.RegistrationInfo.Description='PearlOS fallback launcher for Strata; runs as the Strata task owner.'
$src=$t.Definition
$action=$def.Actions.Create(0)
$action.Path=$src.Actions.Item(1).Path
$action.Arguments=$src.Actions.Item(1).Arguments
$action.WorkingDirectory=$src.Actions.Item(1).WorkingDirectory
$user=[string]$src.Principal.UserId
$def.Principal.UserId=$user
$def.Principal.LogonType=2
$def.Principal.RunLevel=0
$def.Settings.Enabled=$true
$def.Settings.DisallowStartIfOnBatteries=$false
$def.Settings.StopIfGoingOnBatteries=$false
$def.Settings.ExecutionTimeLimit='PT10M'
$def.Settings.MultipleInstances=2
$fallback=$folder.RegisterTaskDefinition('PearlOSStrataFallback',$def,6,$user,$null,2,$null)
$null=$fallback.Run($null)
"""
    else:
        raise ValueError(action)
    try:
        out = powershell(script, timeout=30)
        if out and out.strip():
            log_event("handoff", f"{TASK} {action}: {' '.join(out.split())[:200]}")
        return out
    except Exception as e:
        if check:
            raise RuntimeError(f"Task Scheduler {action} {TASK}: {error_text(e)}") from e
        log_event("handoff-err", f"Task Scheduler {action} {TASK}: {error_text(e)}")
        return None


class Handoff:
    def __init__(self, agent):
        self.a = agent
        self.lock = threading.Lock()
        self.force_control = threading.Lock()
        self.force_interrupt = threading.Event()

    def mode(self):
        return self.a.rt.get("handoff_mode") or "auto"

    def set_mode(self, mode):
        with self.a.lock:
            self.a.rt["handoff_mode"] = mode
        self.a.save_runtime()
        try:
            write_mining_flag(mode == "mine")
        except OSError as e:
            log_event("handoff-err", f"could not update mining flag: {error_text(e)}")

    def status(self):
        a = self.a
        ai = dict(a.ai_status or {})
        serving = health(a.conf())
        return {
            "ok": True,
            "mode": self.mode(),
            "force_mining": self.forced(),
            "mining_flag": self.mode() == "mine",
            "client_launch_needed": bool(getattr(self, "client_launch_needed", False) and self.mode() == "ai" and not serving),
            "model_loaded": bool(serving or ai.get("active")),
            "model_serving": serving,
            "mining": a.miner.is_running(),
            "safety_stopped": bool(getattr(a, "safety", None) and a.safety.blocked()),
            "paused": bool(a.miner.paused),
            "pause_reason": a.miner.pause_reason if a.miner.paused else None,
            "total_vram_mb": ai.get("total_vram_mb"),
            "non_miner_vram_mb": ai.get("non_miner_vram_mb"),
        }

    def forced(self):
        return bool(self.a.rt.get("force_mining", False))

    def refuse_ai(self, source="ai"):
        log_event("handoff", f"refused {source} request: Force Mining is enabled")
        st = self.status()
        st.update({"ok": False, "prepared": False, "client_launch_needed": False,
                   "force_mining": True,
                   "error": "Force Mining is enabled; turn it off before switching to AI"})
        return 409, st

    def set_force(self, enabled):
        a = self.a
        if not isinstance(enabled, bool):
            return 400, {"ok": False, "error": "enabled must be true or false"}
        with self.force_control:
            # A pending AI handoff can wait several minutes for Strata.
            # Ask it to stop waiting so Force Mining can take over.
            if enabled:
                self.force_interrupt.set()
            try:
                acquired = self.lock.acquire(timeout=60 if enabled else 10)
            finally:
                self.force_interrupt.clear()
            if not acquired:
                return 409, {"ok": False, "error": "another AI handoff is in progress",
                             "force_mining": self.forced()}
            try:
                previous = self.forced()
                if enabled:
                    if previous and self.mode() == "mine":
                        gs = a.rt.get("gpu_sharing") or {}
                        if not gs.get("manual_pause") and not a.miner.paused and a.miner.desired_running:
                            st = self.status()
                            st.update({"ok": True, "message": "Force Mining is on"})
                            return 200, st
                    with a.lock:
                        a.rt["force_mining"] = True
                    a.save_runtime()
                    self.client_launch_needed = False
                    try:
                        code, st = self.to_mine()
                    except Exception as e:
                        code, st = 500, {"ok": False, "error": str(e)}
                    if code != 200 and self.mode() != "mine":
                        with a.lock:
                            a.rt["force_mining"] = previous
                        a.save_runtime()
                    log_event("handoff", f"Force Mining enable -> {code}")
                    st["force_mining"] = self.forced()
                    if code == 200:
                        st["message"] = "Force Mining is on; AI requests will be refused"
                    return code, st

                if not previous:
                    st = self.status()
                    st.update({"ok": True, "message": "Force Mining is off"})
                    return 200, st
                with a.policy_lock:
                    with a.lock:
                        a.rt["force_mining"] = False
                    self.set_mode("auto")
                    a.ai_last_seen = 0.0
                self.restore_task(start=False)
                a._apply_gpu_sharing_policy()
                if a.run_miner and a.miner.desired_running and not a.miner.paused and not a.miner.ai_hold_check() and not a.miner.is_running():
                    a.miner.start()
                log_event("handoff", "Force Mining disabled; normal AI-first behaviour restored")
                st = self.status()
                st.update({"ok": True, "message": "Force Mining is off; AI has priority again"})
                return 200, st
            finally:
                self.lock.release()

    def restore_task(self, start=False):
        """Enable a task left disabled by older releases; optionally start it."""
        primary = "run" if start else "enable"
        try:
            task(primary)
            log_event("handoff", f"ai: Task Scheduler COM {primary} succeeded for {TASK} as {account_name()}")
            return True
        except Exception as e:
            log_event("handoff-err", f"{primary} failed for {TASK} as {account_name()}: {error_text(e)}")

        fallback = "fallback" if start else "fallback-enable"
        name = "Start-ScheduledTask" if start else "Enable-ScheduledTask"
        log_event("handoff", f"falling back to {name} for {TASK}")
        try:
            task(fallback)
            log_event("handoff", f"fallback {name} succeeded for {TASK}")
            return True
        except Exception as e:
            log_event("handoff-err", f"fallback {name} failed for {TASK}: {error_text(e)}")
        return False

    def start_user_fallback(self):
        log_event("handoff", "falling back to launching the existing Strata launcher in the task owner's session")
        try:
            import pearl_user_launch
            result = pearl_user_launch.launch_as_user(powershell, TASK)
            log_event("handoff", result)
            self.user_launch_at = time.time()
            return True
        except Exception as e:
            log_event("handoff-err", f"user-session Strata launch failed: {error_text(e)}")
            self.client_launch_needed = True
            log_event("handoff", f"waiting for {TASK} periodic restart or a launch by the task owner; mining remains paused")
            return False

    def migrate(self):
        """Recover tasks disabled by win2 without stopping or starting the model."""
        if os.name != "nt":
            return
        with self.lock:
            if self.forced() and self.mode() != "mine":
                self.set_mode("mine")
            mode = self.mode()
            try:
                write_mining_flag(mode == "mine")
            except OSError as e:
                log_event("handoff-err", f"could not update mining flag: {error_text(e)}")
            if self.a.rt.get("handoff_mode"):
                ok = self.restore_task(start=False)
                if not ok:
                    log_event("handoff-err", f"could not restore {TASK} at startup; ai will retry")

    def to_mine(self):
        a = self.a
        port = strata_port(a.conf())
        previous = self.mode()
        # Publish the mining flag before stopping Strata. The existing Strata
        # watchdog already exits when /api/ai-handoff/status reports mode=mine.
        with a.policy_lock:
            a.handoff_transition = True
            try:
                self.set_mode("mine")
            except Exception:
                a.handoff_transition = False
                raise
        try:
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
            log_event("handoff-err", f"mine failed while stopping Strata; restoring AI mode (previous mode: {previous})")
            with a.policy_lock:
                self.set_mode("ai")
                a.miner.set_paused(True, AI_REASON)
                a.handoff_transition = False
            if not self.restore_task(start=False):
                log_event("handoff-err", f"{TASK} could not be re-enabled after failed mine; ai will retry")
            try:
                if not health(a.conf()) and not list_strata(port):
                    if not self.restore_task(start=True):
                        self.start_user_fallback()
            except Exception as e:
                log_event("handoff-err", f"could not recover Strata after failed mine: {error_text(e)}")
            raise

        try:
            with a.policy_lock:
                a.handoff_transition = False
                with a.lock:
                    a.rt.setdefault("gpu_sharing", {})["manual_pause"] = False
                self.set_mode("mine")
                a.miner.desired_running = True
                if hasattr(a.miner, "reset_backoff"):
                    a.miner.reset_backoff()
                from pearl_gpu import detect_ai_gpu_usage
                ai = detect_ai_gpu_usage(a.conf(), miner_running=a.miner.is_running())
                a.ai_status = ai
                if ai["active"] and not self.forced():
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
        finally:
            a.handoff_transition = False
        log_event("handoff", "Strata stopped; handed GPU to mining; StrataGlimmerServe was not disabled")
        st = self.status()
        if st["paused"] or not (st["mining"] or not a.run_miner):
            st["ok"] = False
            st["error"] = st["pause_reason"] or a.miner.last_error or "miner did not start"
            return 409, st
        return 200, st

    def prepare_ai(self):
        a = self.a
        with a.policy_lock:
            if self.forced():
                log_event("handoff", "refused ai transition: Force Mining is enabled")
                raise RuntimeError("Force Mining is enabled; turn it off before switching to AI")
            self.set_mode("ai")
            with a.miner.lock:
                a.miner.set_paused(True, AI_REASON)
                if a.miner.is_running():
                    a.miner.stop(reset_gpu_clocks=True)
                a.miner.pause_reason = AI_REASON
                fan = getattr(a, "fan", None)
                if fan is not None:
                    try:
                        fan.release("AI handoff")
                    except Exception as e:
                        log_event("fan-err", f"could not restore stock fan control for AI: {e}")
        # Give the driver a moment to release the miner's memory.
        time.sleep(1)

    def to_ai(self, client_launch=False):
        a = self.a
        port = strata_port(a.conf())
        self.prepare_ai()
        self.client_launch_needed = False

        if client_launch:
            # The CLI caller is the task owner. Return after mining has stopped
            # so that caller can start its own scheduled task immediately.
            self.client_launch_needed = not health(a.conf())
            log_event("handoff", "ai: miner stopped; task owner will start Strata through pearl-ai")
            st = self.status()
            st["prepared"] = True
            return 200, st

        fallback_used = False
        user_fallback_used = False

        def user_fallback():
            nonlocal user_fallback_used
            if not user_fallback_used:
                user_fallback_used = True
                return self.start_user_fallback()
            return False

        if health(a.conf()):
            if not self.restore_task(start=False):
                log_event("handoff-err", f"Strata is serving, but {TASK} could not be confirmed enabled")
        else:
            loading = False
            try:
                loading = bool(list_strata(port))
            except Exception as e:
                log_event("handoff-err", f"ai: could not list Strata processes; starting task anyway: {error_text(e)}")
            if loading:
                log_event("handoff", "ai: Strata is already loading; waiting for it")
                self.restore_task(start=False)
            else:
                if not self.restore_task(start=True):
                    fallback_used = True
                    user_fallback()

        log_event("handoff", f"miner stopped; handed GPU to AI; waiting for port {port}")
        try:
            # Allow one full three-minute watchdog interval plus model loading.
            timeout = max(10, int(a.conf().get("STRATA_START_TIMEOUT_SECONDS") or 300))
        except ValueError:
            timeout = 300
        began = time.time()
        deadline = began + timeout
        checked_at = began
        last_recovery = began
        while True:
            if self.force_interrupt.is_set():
                log_event("handoff", "ai wait interrupted by Force Mining")
                st = self.status()
                st.update({"ok": False, "error": "AI handoff interrupted by Force Mining"})
                return 409, st
            if health(a.conf()):
                with a.policy_lock:
                    a._apply_gpu_sharing_policy()
                self.client_launch_needed = False
                log_event("handoff", f"ai: Strata is serving on port {port}")
                st = self.status()
                st["ready"] = True
                return 200, st
            now = time.time()
            if now >= deadline:
                st = self.status()
                error = f"Strata did not become ready on port {port} within {timeout} seconds; mining remains paused"
                log_event("handoff-err", "ai: " + error)
                st.update({"ok": False, "ready": False, "error": error})
                return 504, st

            if now - checked_at >= 15:
                checked_at = now
                try:
                    absent = not list_strata(port)
                except Exception as e:
                    absent = False
                    log_event("handoff-err", f"ai: could not check Strata processes: {error_text(e)}")
                if absent and not health(a.conf()):
                    if not fallback_used:
                        fallback_used = True
                        log_event("handoff-err", f"ai: Strata has not started; falling back to Start-ScheduledTask {TASK}")
                        try:
                            task("fallback")
                            log_event("handoff", f"fallback Start-ScheduledTask succeeded for {TASK}")
                        except Exception as e:
                            log_event("handoff-err", f"fallback Start-ScheduledTask failed for {TASK}: {error_text(e)}")
                            user_fallback()
                    elif not user_fallback_used:
                        user_fallback()
                    elif now - last_recovery >= 30:
                        # A previous user-session launch may still be starting.
                        self.client_launch_needed = True
                        last_recovery = now
            time.sleep(2)

    def enforce_mining(self):
        """Compensate only for Hermes' override that makes its watchdog ignore mining mode."""
        a = self.a
        if os.name != "nt" or self.mode() != "mine" or self.lock.locked():
            return
        override = a.conf().get("HERMES_GPU_SWITCH_DISABLED_FILE") or "D:/hermes/gpu-switch.disabled"
        if not self.forced() and not os.path.exists(override):
            return
        # Do the relatively slow process scan first, without holding the handoff
        # lock, so a user's ai request is not rejected as a conflicting handoff.
        port = strata_port(a.conf())
        if not list_strata(port):
            return
        if not self.lock.acquire(blocking=False):
            return
        try:
            with a.policy_lock:
                if self.mode() != "mine":
                    return
                procs = list_strata(port)
                if procs:
                    if self.forced():
                        log_event("handoff", "Strata started while Force Mining is enabled; stopping Strata to keep mining")
                    else:
                        log_event("handoff", "Hermes watchdog restarted Strata while gpu-switch.disabled ignores mining mode; stopping Strata to keep mining")
                    pids = {int(p["pid"]) for p in procs}
                    for p in procs:
                        if int(p.get("ppid") or 0) not in pids:
                            run(["taskkill", "/PID", str(int(p["pid"])), "/T", "/F"], check=False)
        finally:
            self.lock.release()

    def request(self, action, client_launch=False):
        if action == "status":
            return 200, self.status()
        if action == "ai" and (self.forced() or self.force_interrupt.is_set()):
            return self.refuse_ai()
        # A brief background check must not cause a user's handoff to fail.
        if not self.lock.acquire(timeout=3):
            return 409, {"ok": False, "error": "another AI handoff is in progress"}
        try:
            if action == "ai" and (self.forced() or self.force_interrupt.is_set()):
                return self.refuse_ai()
            if os.name != "nt":
                return 400, {"ok": False, "error": "AI handoff requires Windows"}
            if action == "mine":
                self.client_launch_needed = False
                return self.to_mine()
            return self.to_ai(client_launch=True) if client_launch else self.to_ai()
        except Exception as e:
            log_event("handoff-err", f"{action}: {e}")
            return 500, {"ok": False, "error": str(e)}
        finally:
            self.lock.release()
