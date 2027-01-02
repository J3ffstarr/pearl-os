"""SRBMiner-Multi Windows downloader, argument builder, process supervisor, and API client."""
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
import zipfile

from pearl_common import data_dir, log_dir, log_event
from pearl_gpu import _effective_oc, apply_oc, query_gpus, reset_clocks

SRBMINER_DEFAULT_VERSION = "4.0.1"
SRBMINER_WIN64_MD5 = {
    "4.0.1": "cbffb26388996e11d855a3b3fb349198",
}
LUCKYPOOL_PEARL_FAILOVERS = (
    "pearl-ca2.luckypool.io",
    "pearl-us-west.luckypool.io",
    "pearl-us-central.luckypool.io",
    "pearl-ca1.lproute.com",
)


def srbminer_dir(ver):
    vtag = ver.replace(".", "-")
    return os.path.join(data_dir(), "srbminer", f"SRBMiner-Multi-{vtag}")


def srbminer_exe(ver):
    return os.path.join(srbminer_dir(ver), "SRBMiner-MULTI.exe")


def ensure_srbminer(ver=SRBMINER_DEFAULT_VERSION, expected_md5=None):
    exe = srbminer_exe(ver)
    if os.path.isfile(exe):
        return exe
    vtag = ver.replace(".", "-")
    base = os.path.join(data_dir(), "srbminer")
    os.makedirs(base, exist_ok=True)
    zip_path = os.path.join(base, f"SRBMiner-Multi-{vtag}-win64.zip")
    url = f"https://github.com/doktor83/SRBMiner-Multi/releases/download/{ver}/SRBMiner-Multi-{vtag}-win64.zip"
    md5_want = (expected_md5 or SRBMINER_WIN64_MD5.get(ver) or "").strip().lower()

    log_event("miner-dl", f"Downloading SRBMiner-Multi {ver} for Windows")
    req = urllib.request.Request(url, headers={"User-Agent": "PearlOS-Windows/1.0"})
    with urllib.request.urlopen(req, timeout=180) as r, open(zip_path, "wb") as f:
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            f.write(chunk)

    if md5_want:
        h = hashlib.md5()
        with open(zip_path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        got = h.hexdigest().lower()
        if got != md5_want:
            try:
                os.remove(zip_path)
            except OSError:
                pass
            raise RuntimeError(f"SRBMiner {ver} MD5 mismatch: got {got}, expected {md5_want}")

    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(base)
    if not os.path.isfile(exe):
        raise RuntimeError(f"SRBMiner binary not found after extract: {exe}")
    log_event("miner-dl", f"Installed SRBMiner-Multi {ver} (checksum verified)")
    return exe


def build_failover_pools(conf, pool, algo, sheet=None):
    backups = []

    def add(b):
        b = (b or "").strip()
        if b and b != pool and b not in backups:
            backups.append(b)

    add(conf.get("POOL_BACKUP"))
    for i in (2, 3, 4, 5):
        add(conf.get(f"POOL_BACKUP{i}"))
    if isinstance(sheet, dict):
        add(sheet.get("pool_backup"))
        for b in sheet.get("pools_extra") or []:
            add(b)

    auto = str(conf.get("POOL_AUTO_BACKUPS") or "yes").strip().lower()
    if auto != "no" and algo == "pearlhash" and ("luckypool.io" in pool or "lproute.com" in pool):
        pport = pool.rsplit(":", 1)[-1] if ":" in pool else "3360"
        if not pport.isdigit():
            pport = "3360"
        phost = pool.split("://", 1)[-1].split(":", 1)[0]
        for h in LUCKYPOOL_PEARL_FAILOVERS:
            if h != phost:
                add(f"{h}:{pport}")
    return backups


def build_miner_args(conf, gpus=None, sheet=None, oc_override=None):
    sheet = sheet if isinstance(sheet, dict) else {}
    wallet = str(sheet.get("wallet") or conf.get("WALLET") or "").strip()
    pool = str(sheet.get("pool") or conf.get("POOL") or "pearl-ca1.luckypool.io:3360").strip()
    worker = str(sheet.get("worker") or conf.get("WORKER_NAME") or "3DBRICK").strip()
    password = str(sheet.get("password") or conf.get("PASSWORD") or "x").strip()
    tls = str(sheet.get("tls") if sheet.get("tls") is not None else (conf.get("TLS") or "false")).strip().lower()
    algo = str(sheet.get("algo") or conf.get("ALGO") or "pearlhash").strip()
    extra = str(sheet.get("extra_args") or conf.get("EXTRA_ARGS") or "").strip()

    if not wallet or wallet.startswith("CHANGE"):
        raise ValueError("WALLET is not set in pearl.conf")

    log_file = os.path.join(log_dir(), "srbminer.log")
    args = [
        "--disable-cpu",
        "--algorithm-gpu", algo,
        "--pool", pool,
        "--wallet", wallet,
        "--worker", worker,
        "--password", password,
        "--tls", tls,
        "--api-enable",
        "--api-port", "21550",
        "--api-rig-name", worker,
        "--log-file", log_file,
    ]
    backups = build_failover_pools(conf, pool, algo, sheet=sheet)

    def pool_entry(value):
        value_tls = tls
        if "://" in value:
            scheme, value = value.split("://", 1)
            if scheme.lower() in ("tls", "ssl"):
                value_tls = "true"
        return value, value_tls

    # SRBMiner treats each repeated --pool as another algorithm. Failover pools
    # for one algorithm must be a comma-separated list under a single --pool.
    entries = [pool_entry(pool)] + [pool_entry(b) for b in backups]
    args[args.index("--pool") + 1] = ",".join(v for v, _ in entries)
    tls_values = [t for _, t in entries]
    if len(set(tls_values)) > 1:
        args[args.index("--tls") + 1] = ",".join(tls_values)
    else:
        args[args.index("--tls") + 1] = tls_values[0]
    if backups:
        args += [
            "--give-up-limit", str(conf.get("POOL_GIVE_UP_LIMIT") or "3"),
            "--main-pool-reconnect", str(conf.get("POOL_MAIN_RECONNECT") or "10"),
        ]

    gpus = gpus if gpus is not None else []
    eff = _effective_oc(conf, gpus, oc_override)
    co, mo = eff["core_offset"], eff["mem_offset"]
    if gpus:
        ids = ",".join(str(i) for i in range(len(gpus)))
        if "," in co or "," in mo:
            args += ["--gpu-id", ids]
        if co:
            args += ["--gpu-coffset", co]
        if mo:
            args += ["--gpu-moffset", mo]
    if extra:
        args += extra.split()
    return args


def query_srbminer_api(port=21550, timeout=3):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def cleanup_windows_miners():
    """Stop leftover PearlOS SRBMiner processes, including watchdog children."""
    if os.name != "nt":
        return
    import base64
    from pearl_gpu import query_os_processes

    candidates = [p for p in query_os_processes()
                  if str(p.get("name", "")).lower() in ("srbminer-multi.exe", "srbminer-multi")]
    if not candidates:
        return
    root = os.path.normcase(os.path.abspath(os.path.join(data_dir(), "srbminer"))) + os.sep
    script = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = [IO.Path]::GetFullPath($env:PEARL_MINER_CLEANUP_ROOT).TrimEnd('\') + '\'
for ($attempt = 0; $attempt -lt 3; $attempt++) {
    $remaining = @(Get-CimInstance Win32_Process -Filter "Name='SRBMiner-MULTI.exe'")
    $found = $false
    foreach ($p in $remaining) {
        $proc = Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue
        if (-not $proc -or $proc.ProcessName -ne 'SRBMiner-MULTI') { continue }
        $path = [string]$p.ExecutablePath
        if (-not $path) {
            try { $path = [string]$proc.Path } catch {}
        }
        if (-not $path) {
            if (-not (Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue)) { continue }
            if ($attempt -lt 2) { $found = $true; continue }
            throw "Cannot verify executable path for SRBMiner pid $($p.ProcessId)"
        }
        if ([IO.Path]::GetFullPath($path).StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) {
            $found = $true
            try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop } catch {
                if (Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue) {
                    if ($attempt -eq 2) { throw }
                }
            }
            Wait-Process -Id $p.ProcessId -Timeout 10 -ErrorAction SilentlyContinue
            if (-not (Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue)) {
                Write-Output ("cleaned " + $p.ProcessId)
            }
        }
    }
    if (-not $found) { break }
    Start-Sleep -Milliseconds 200
}
"""
    env = dict(os.environ)
    env["PEARL_MINER_CLEANUP_ROOT"] = root
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    r = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
        capture_output=True, text=True, errors="replace", timeout=30, env=env,
        stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if r.returncode:
        msg = (r.stderr or r.stdout or "unknown error").strip()[:240]
        log_event("miner-err", f"could not clean up leftover SRBMiner processes: {msg}")
        raise RuntimeError(f"could not clean up leftover SRBMiner processes: {msg}")
    if r.stdout.strip():
        log_event("miner", "cleaned up SRBMiner processes: " + ", ".join(r.stdout.splitlines()).replace("cleaned ", ""))

class MinerManager:
    def __init__(self, get_conf, get_state):
        self.get_conf = get_conf
        self.get_state = get_state
        self.lock = threading.RLock()
        self.proc = None
        self.started_at = 0.0
        self.desired_running = True
        self.paused = False
        self.pause_reason = ""
        self.last_error = None
        self.version = SRBMINER_DEFAULT_VERSION
        self.restart_failures = 0
        self.retry_at = 0.0
        self.exit_recorded = False

    def reset_backoff(self):
        with self.lock:
            self._record_exit()
            self.restart_failures = 0
            self.retry_at = 0.0

    def _backoff(self, reason):
        self.restart_failures += 1
        delay = min(300, 10 * (2 ** min(self.restart_failures - 1, 5)))
        self.retry_at = time.time() + delay
        self.last_error = f"{reason}; retrying in {delay} seconds"
        log_event("miner-err", self.last_error)

    def _record_exit(self):
        p = self.proc
        if p is None or self.exit_recorded:
            return
        code = p.poll()
        if code is None:
            return
        self.exit_recorded = True
        now = time.time()
        runtime = max(0, now - self.started_at)
        if runtime >= 120:
            self.restart_failures = 0
        detail = ""
        for name in ("srbminer-console.log", "srbminer.log"):
            try:
                with open(os.path.join(log_dir(), name), "rb") as f:
                    f.seek(0, os.SEEK_END)
                    size = f.tell()
                    f.seek(max(0, size - 4096))
                    lines = [x.strip() for x in f.read().decode("utf-8", "replace").splitlines() if x.strip()]
                if lines:
                    detail = " | ".join(lines[-3:])
                    break
            except OSError:
                pass
        # Avoid sending wallet or pool credentials to the dashboard event feed.
        try:
            c = self.get_conf()
            sheet = self.get_state().get("sheet") or {}
            secrets = [c.get("WALLET"), c.get("PASSWORD"), c.get("DASHBOARD_TOKEN")]
            if isinstance(sheet, dict):
                secrets += [sheet.get("wallet"), sheet.get("password")]
            for value in secrets:
                value = str(value or "")
                if len(value) >= 4:
                    detail = detail.replace(value, "[redacted]")
        except Exception:
            pass
        detail = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", detail)
        log_event("miner-err", f"SRBMiner exited unexpectedly pid={p.pid} code={code} after {int(runtime)}s")
        if detail:
            log_event("miner-err", "SRBMiner output: " + detail[-260:])
        self._backoff(f"SRBMiner exited with code {code}")

    def is_running(self):
        with self.lock:
            return self.proc is not None and self.proc.poll() is None

    def start(self):
        with self.lock:
            self.desired_running = True
            safety = getattr(self, "safety", None)
            if safety is not None and safety.blocked():
                return False, safety.message()
            hold = getattr(self, "ai_hold_check", None)
            if hold and hold():
                return False, "mining paused: handed over to AI (Strata)"
            if self.paused:
                return False, f"mining paused: {self.pause_reason}"
            if self.is_running():
                return True, "already running"
            self._record_exit()
            if time.time() < self.retry_at:
                remaining = max(1, int(self.retry_at - time.time() + 0.999))
                return False, f"miner restart delayed for {remaining} seconds after failure"
            try:
                return self._start()
            except Exception as e:
                self._backoff(f"could not start SRBMiner: {e}")
                raise

    def _start(self):
        cleanup_windows_miners()
        safety = getattr(self, "safety", None)
        if safety is not None:
            ok, msg = safety.before_start()
            if not ok:
                return False, msg
        conf = self.get_conf()
        st = self.get_state()
        ver = str(st.get("miner_version") or conf.get("SRBMINER_VERSION") or SRBMINER_DEFAULT_VERSION)
        self.version = ver
        exe = ensure_srbminer(ver, conf.get("SRBMINER_MD5"))
        gpus = query_gpus()
        apply_oc(conf, st.get("oc"))
        args = build_miner_args(conf, gpus=gpus, sheet=st.get("sheet"), oc_override=st.get("oc"))
        env = dict(os.environ)
        env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
        creation = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        directory = log_dir()
        for name in ("srbminer-console.log", "srbminer.log"):
            path = os.path.join(directory, name)
            try:
                if os.path.exists(path):
                    os.replace(path, path + ".previous")
            except OSError as e:
                log_event("miner-err", f"could not rotate {name}: {e}")
        output = None
        try:
            try:
                output = open(os.path.join(directory, "srbminer-console.log"), "wb")
            except OSError as e:
                log_event("miner-err", f"could not open miner console log: {e}")
            target = output if output is not None else subprocess.DEVNULL
            self.proc = subprocess.Popen(
                [exe] + args,
                cwd=os.path.dirname(exe),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=target,
                stderr=subprocess.STDOUT if output is not None else subprocess.DEVNULL,
                creationflags=creation,
            )
        finally:
            if output is not None:
                output.close()
        self.started_at = time.time()
        self.exit_recorded = False
        self.last_error = None
        log_event("miner", f"started SRBMiner {ver} pid={self.proc.pid}")
        return True, f"started SRBMiner {ver}"

    def stop(self, reset_gpu_clocks=False):
        with self.lock:
            if time.time() - self.started_at >= 120 and self.is_running():
                self.restart_failures = 0
                self.retry_at = 0.0
            else:
                self._record_exit()
            p = self.proc
            self.proc = None
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=8)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
            try:
                cleanup_windows_miners()
            finally:
                fan = getattr(self, "fan", None)
                if fan is not None:
                    try:
                        fan.release("AI handoff" if self.paused else "mining stopped")
                    except Exception as e:
                        log_event("fan-err", f"could not restore stock fan control: {e}")
                if reset_gpu_clocks:
                    reset_clocks(len(query_gpus()) or 1)
            log_event("miner", "stopped SRBMiner")
            return True, "stopped"

    def restart(self):
        with self.lock:
            safety = getattr(self, "safety", None)
            if safety is not None and safety.blocked():
                return False, safety.message()
            self.stop(reset_gpu_clocks=False)
            self.restart_failures = 0
            self.retry_at = 0.0
            self.desired_running = True
            if self.paused:
                return True, f"stopped (currently paused: {self.pause_reason})"
            return self.start()

    def set_paused(self, paused, reason=""):
        with self.lock:
            if paused and not self.paused:
                self.paused = True
                self.pause_reason = reason or "paused"
                self.stop(reset_gpu_clocks=True)
                log_event("gpu-share", f"mining paused: {self.pause_reason}")
            elif paused and self.paused:
                self.pause_reason = reason or self.pause_reason
            elif not paused and self.paused:
                self.paused = False
                self.pause_reason = ""
                log_event("gpu-share", "mining resumed")
                if self.desired_running:
                    try:
                        self.start()
                    except Exception as e:
                        self.last_error = str(e)
