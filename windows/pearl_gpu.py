"""NVIDIA GPU telemetry, OC control, clock reset, and AI GPU-sharing detection for Windows."""
import csv
import io
import math
import os
import re
import subprocess
import threading
from functools import wraps

from pearl_common import log_event

DEFAULT_AI_PROCESS_NAMES = (
    "strata", "llama-server", "ollama", "koboldcpp", "vllm", "comfyui",
)
DEFAULT_IGNORE_PROCESS_NAMES = (
    "srbminer", "hermes", "dwm", "csrss", "explorer", "chrome", "msedge",
    "firefox", "shellhost", "teamviewer", "nvidia overlay",
)


def _run_smi(args, timeout=10):
    creation = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        r = subprocess.run(
            ["nvidia-smi"] + list(args),
            capture_output=True, text=True, timeout=timeout, creationflags=creation,
        )
        return r.returncode, r.stdout, r.stderr
    except Exception as e:
        return -1, "", str(e)


def query_gpus():
    rc, out, _ = _run_smi([
        "--query-gpu=index,name,temperature.gpu,fan.speed,power.draw,power.limit,clocks.gr,clocks.mem,utilization.gpu",
        "--format=csv,noheader,nounits",
    ])
    if rc != 0:
        return []
    gpus = []
    for line in out.strip().splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) >= 9:
            gpus.append(dict(zip(
                ["index", "name", "temp", "fan", "power", "plimit", "core", "mem", "util"], p
            )))
    return gpus


def query_driver():
    rc, out, _ = _run_smi(["--query-gpu=driver_version", "--format=csv,noheader"])
    return out.strip().splitlines()[0].strip() if rc == 0 and out.strip() else None


def _nth(val, i):
    if val is None:
        return ""
    s = str(val).strip()
    if not s:
        return ""
    if "," not in s:
        return s
    parts = [x.strip() for x in s.split(",")]
    return parts[i] if i < len(parts) else ""


OC_FIELDS = ("power_limit", "lock_core_clock", "lock_mem_clock", "core_offset", "mem_offset")


def normalize_oc(body):
    """Accept both flat settings and the dashboard's per-GPU payload."""
    if not isinstance(body, dict):
        return {}
    out = {k: v for k, v in body.items() if k != "gpus"}
    gpus = body.get("gpus")
    if isinstance(gpus, list):
        ordered = sorted((g for g in gpus if isinstance(g, dict)), key=lambda g: int(g.get("index", 0) or 0))
        for key in OC_FIELDS:
            if any(g.get(key) is not None for g in ordered):
                values = [str(g.get(key, "")) if g.get(key) is not None else "" for g in ordered]
                out[key] = values[0] if len(set(values)) == 1 else ",".join(values)
    return out


def _saved(value):
    return "" if value is None else str(value)


def _effective_oc(conf, gpus, oc_override=None):
    oc = normalize_oc(oc_override or {})
    profile = str(oc.get("profile") or conf.get("PROFILE") or "auto").strip().lower()
    pl = oc.get("power_limit") if oc.get("power_limit") is not None else conf.get("POWER_LIMIT", "")
    lc = oc.get("lock_core_clock") if oc.get("lock_core_clock") is not None else conf.get("LOCK_CORE_CLOCK", "")
    lm = oc.get("lock_mem_clock") if oc.get("lock_mem_clock") is not None else conf.get("LOCK_MEM_CLOCK", "")
    co = oc.get("core_offset") if oc.get("core_offset") is not None else conf.get("CORE_OFFSET", "")
    mo = oc.get("mem_offset") if oc.get("mem_offset") is not None else conf.get("MEM_OFFSET", "")

    if isinstance(pl, list):
        pl = ",".join(str(x) for x in pl)
    if isinstance(lc, list):
        lc = ",".join(str(x) for x in lc)
    if isinstance(lm, list):
        lm = ",".join(str(x) for x in lm)
    if isinstance(co, list):
        co = ",".join(str(x) for x in co)
    if isinstance(mo, list):
        mo = ",".join(str(x) for x in mo)

    names = [g.get("name", "") for g in gpus]
    all_4090 = bool(names) and all("4090" in n for n in names)

    if profile == "auto":
        if all_4090:
            if not str(pl).strip():
                pl = "400"
            if not str(lc).strip():
                lc = "2505"
            if not str(co).strip():
                co = "250"
        else:
            if not str(pl).strip():
                pl = "180"
            if not str(lc).strip():
                lc = "1560"
            if not str(lm).strip():
                lm = "5001"
            if not str(co).strip():
                co = "150"
    elif profile == "bottom":
        if not str(pl).strip():
            pl = "140,160,160,160,160,160"
        if not str(lc).strip():
            lc = "1560"
        if not str(lm).strip():
            lm = "5001"
        if not str(co).strip():
            co = "150"
    elif profile == "none":
        pl = lc = lm = co = mo = ""

    return {
        "profile": profile,
        "power_limit": _saved(pl),
        "lock_core_clock": _saved(lc),
        "lock_mem_clock": _saved(lm),
        "core_offset": _saved(co),
        "mem_offset": _saved(mo),
    }


gpu_control_lock = threading.RLock()
safety_controller = None


def _gpu_synchronized(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with gpu_control_lock:
            return fn(*args, **kwargs)
    return wrapped


@_gpu_synchronized
def apply_oc(conf, oc_override=None):
    """Apply power limits and locked clocks via nvidia-smi, clamping to HARD_MAX_POWER."""
    gpus = query_gpus()
    if not gpus:
        return {"ok": False, "applied": [], "note": "no NVIDIA GPUs detected"}
    eff = _effective_oc(conf, gpus, oc_override)
    if eff["profile"] == "none":
        return _apply_safety_cap_without_profile(gpus)

    hard_max = str(conf.get("HARD_MAX_POWER") or "").strip()
    applied = []
    for i in range(len(gpus)):
        pl = _nth(eff["power_limit"], i)
        if pl and pl != "0":
            try:
                pl_int = int(round(float(pl)))
                cap = _nth(hard_max, i)
                if cap:
                    cap_int = int(round(float(cap)))
                    if cap_int > 0 and pl_int > cap_int:
                        pl_int = cap_int
                safety = safety_controller
                if safety is not None and safety.state.get("cap"):
                    pl_int = min(pl_int, int(safety.state["cap"]))
                rc, _, err = _run_smi(["-i", str(i), "-pl", str(pl_int)])
                applied.append(f"gpu{i}:pl={pl_int}W" + ("" if rc == 0 else f"({err.strip()[:40]})"))
            except ValueError:
                pass
        lc = _nth(eff["lock_core_clock"], i)
        if lc and float(lc) != 0:
            rc, _, err = _run_smi(["-i", str(i), "-lgc", str(int(round(float(lc))))])
            applied.append(f"gpu{i}:lgc={lc}" + ("" if rc == 0 else f"({err.strip()[:40]})"))
        elif lc:
            rc, _, err = _run_smi(["-i", str(i), "-rgc"])
            applied.append(f"gpu{i}:core=unlocked" + ("" if rc == 0 else f"({err.strip()[:40]})"))
        lm = _nth(eff["lock_mem_clock"], i)
        if lm and float(lm) != 0:
            rc, _, err = _run_smi(["-i", str(i), "-lmc", str(int(round(float(lm))))])
            applied.append(f"gpu{i}:lmc={lm}" + ("" if rc == 0 else f"({err.strip()[:40]})"))
        elif lm:
            rc, _, err = _run_smi(["-i", str(i), "-rmc"])
            applied.append(f"gpu{i}:memory=unlocked" + ("" if rc == 0 else f"({err.strip()[:40]})"))

    log_event("oc", "applied " + ", ".join(applied[:6]))
    return {"ok": True, "applied": applied, "effective": eff}


def _apply_safety_cap_without_profile(gpus):
    safety = safety_controller
    if safety is not None and safety.state.get("cap"):
        cap = int(safety.state["cap"])
        for i, g in enumerate(gpus):
            try:
                current = float(g.get("plimit") or 0)
            except ValueError:
                current = 0
            if not current or current > cap:
                _run_smi(["-i", str(i), "-pl", str(cap)])
    return {"ok": True, "applied": [], "effective": _effective_oc({"PROFILE": "none"}, gpus, {"profile": "none"}),
            "note": "PROFILE=none"}


def reset_windows_clock_offsets(gpu_count=1, targets=None):
    """Clear or set clock offsets. Resetting ensures AI never inherits mining offsets."""
    if os.name != "nt":
        return
    import ctypes as c

    class ClockOffsets(c.Structure):
        _fields_ = [
            ("version", c.c_uint), ("type", c.c_int), ("pstate", c.c_int),
            ("clk", c.c_int), ("min", c.c_int), ("max", c.c_int),
        ]

    initialized = False
    try:
        nvml = c.WinDLL("nvml.dll")
        nvml.nvmlInit_v2.restype = c.c_int
        nvml.nvmlShutdown.restype = c.c_int
        nvml.nvmlDeviceGetHandleByIndex_v2.argtypes = [c.c_uint, c.POINTER(c.c_void_p)]
        nvml.nvmlDeviceGetHandleByIndex_v2.restype = c.c_int
        nvml.nvmlDeviceGetClockOffsets.argtypes = [c.c_void_p, c.POINTER(ClockOffsets)]
        nvml.nvmlDeviceGetClockOffsets.restype = c.c_int
        nvml.nvmlDeviceSetClockOffsets.argtypes = [c.c_void_p, c.POINTER(ClockOffsets)]
        nvml.nvmlDeviceSetClockOffsets.restype = c.c_int
        rc = nvml.nvmlInit_v2()
        if rc:
            raise RuntimeError(f"NVML initialization returned {rc}")
        initialized = True
        for i in range(max(1, int(gpu_count or 1))):
            h = c.c_void_p()
            rc = nvml.nvmlDeviceGetHandleByIndex_v2(i, c.byref(h))
            if rc:
                log_event("oc-err", f"could not access GPU {i} to reset clock offsets: NVML {rc}")
                continue
            for kind, label in ((0, "core"), (2, "memory")):
                v = ClockOffsets()
                v.version = c.sizeof(ClockOffsets) | (1 << 24)
                v.type = kind
                v.pstate = 0
                rc = nvml.nvmlDeviceGetClockOffsets(h, c.byref(v))
                if rc:
                    log_event("oc-err", f"gpu{i}: could not read {label} clock offset: NVML {rc}")
                    continue
                previous = v.clk
                desired = 0
                if targets is not None:
                    requested = _nth(targets.get("core_offset" if kind == 0 else "mem_offset", ""), i)
                    if requested == "":
                        continue
                    desired = int(round(float(requested)))
                    desired = max(v.min, min(v.max, desired))
                if previous == desired:
                    continue
                v.clk = desired
                rc = nvml.nvmlDeviceSetClockOffsets(h, c.byref(v))
                check = ClockOffsets()
                check.version = v.version
                check.type = kind
                check.pstate = 0
                read_rc = nvml.nvmlDeviceGetClockOffsets(h, c.byref(check))
                if rc or read_rc or check.clk != desired:
                    log_event("oc-err", f"gpu{i}: failed to set {label} clock offset from {previous} to {desired} MHz (set={rc}, read={read_rc}, current={check.clk})")
                elif targets is None:
                    log_event("oc", f"gpu{i}: reset {label} clock offset from {previous} MHz to 0 for AI")
                else:
                    log_event("oc", f"gpu{i}: set {label} clock offset from {previous} MHz to {desired} MHz")
    except Exception as e:
        log_event("oc-err", f"could not reset GPU clock offsets: {e}")
    finally:
        if initialized:
            nvml.nvmlShutdown()


def reset_clocks(gpu_count=1):
    """Unlock core and memory clocks so local AI (Strata / Muse Glimmer) gets full boost."""
    for i in range(max(1, int(gpu_count or 1))):
        _run_smi(["-i", str(i), "-rgc"])
        _run_smi(["-i", str(i), "-rmc"])
    reset_windows_clock_offsets(gpu_count)


DEFAULT_AI_MODEL_VRAM_MB = 4096


def _base_name(path):
    return str(path or "").strip().replace("\\", "/").rsplit("/", 1)[-1].lower()


def _stem(path):
    base = _base_name(path)
    return base[:-4] if base.endswith(".exe") else base


def parse_memory_mb(value):
    """Return MiB as a float, or None when nvidia-smi reports [N/A] / unknown."""
    try:
        v = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v < 0:
        return None
    return v


def _is_miner(name):
    return "srbminer" in _stem(name)


def model_server_names(conf=None):
    """Configured model servers plus the defaults. Hermes and the legacy generic
    'llama' entry never count as model servers."""
    conf = conf or {}
    names = list(DEFAULT_AI_PROCESS_NAMES)
    for raw in str(conf.get("AI_PROCESS_NAMES") or "").split(","):
        n = raw.strip().lower()
        if n and n not in ("llama",) and not any(x in n for x in DEFAULT_IGNORE_PROCESS_NAMES) and n not in names:
            names.append(n)
    return tuple(names)


def _is_model_server(name, ai_names):
    stem = _stem(name)
    if not stem or any(ig in stem for ig in DEFAULT_IGNORE_PROCESS_NAMES):
        return False
    return any(tok and tok in stem for tok in ai_names)


def parse_compute_apps(csv_text, ai_names=DEFAULT_AI_PROCESS_NAMES):
    """Parse nvidia-smi compute-app CSV. Unknown per-process memory is None."""
    out = []
    for raw in (csv_text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        pid, mem_str = parts[0], parts[-1]
        proc = ",".join(parts[1:-1]).strip()
        out.append({"pid": pid, "name": _base_name(proc), "vram_mb": parse_memory_mb(mem_str)})
    return out


def query_os_processes():
    """All running processes, because nvidia-smi on Windows may omit a model server."""
    out = []
    if os.name == "nt":
        try:
            r = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, errors="replace", timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if r.returncode == 0:
                for row in csv.reader(io.StringIO(r.stdout)):
                    if len(row) >= 2 and row[1].strip().isdigit():
                        out.append({"pid": row[1].strip(), "name": _base_name(row[0]), "vram_mb": None})
        except Exception:
            pass
    return out


def query_total_vram():
    """Total used GPU memory in MiB, or None if unavailable."""
    rc, out, _ = _run_smi(["--query-gpu=memory.used", "--format=csv,noheader,nounits"])
    if rc != 0:
        return None
    vals = [parse_memory_mb(line) for line in out.splitlines() if line.strip()]
    if not vals or any(v is None for v in vals):
        return None
    return sum(vals)


def windows_gpu_process_memory():
    """Per-process dedicated GPU memory from Windows performance counters (MiB).
    Used when nvidia-smi reports [N/A] for per-process memory."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class ValueUnion(ctypes.Union):
            _fields_ = [("longValue", wintypes.LONG), ("doubleValue", ctypes.c_double),
                        ("largeValue", ctypes.c_longlong), ("wideStringValue", wintypes.LPWSTR)]

        class CounterValue(ctypes.Structure):
            _fields_ = [("CStatus", wintypes.DWORD), ("value", ValueUnion)]

        class CounterItem(ctypes.Structure):
            _fields_ = [("szName", wintypes.LPWSTR), ("FmtValue", CounterValue)]

        pdh = ctypes.WinDLL("pdh")
        pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
        pdh.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
        pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        pdh.PdhGetFormattedCounterArrayW.argtypes = [
            ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        for fn in (pdh.PdhOpenQueryW, pdh.PdhAddEnglishCounterW, pdh.PdhCollectQueryData,
                   pdh.PdhGetFormattedCounterArrayW, pdh.PdhCloseQuery):
            fn.restype = ctypes.c_uint32

        query = ctypes.c_void_p()
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) != 0:
            return None
        try:
            counter = ctypes.c_void_p()
            path = "\\GPU Process Memory(*)\\Dedicated Usage"
            if pdh.PdhAddEnglishCounterW(query, path, 0, ctypes.byref(counter)) != 0:
                return None
            if pdh.PdhCollectQueryData(query) != 0:
                return None
            size = wintypes.DWORD(0)
            count = wintypes.DWORD(0)
            fmt = 0x00000200  # PDH_FMT_DOUBLE
            for _ in range(3):
                status = pdh.PdhGetFormattedCounterArrayW(counter, fmt, ctypes.byref(size), ctypes.byref(count), None)
                if status != 0x800007D2:  # PDH_MORE_DATA
                    return None
                buf = ctypes.create_string_buffer(size.value)
                status = pdh.PdhGetFormattedCounterArrayW(counter, fmt, ctypes.byref(size), ctypes.byref(count), buf)
                if status == 0x800007D2:
                    continue
                if status != 0:
                    return None
                items = ctypes.cast(buf, ctypes.POINTER(CounterItem))
                result = {}
                for i in range(count.value):
                    item = items[i]
                    m = re.match(r"pid_(\d+)_", item.szName or "")
                    if m and item.FmtValue.CStatus in (0, 1):
                        pid = m.group(1)
                        result[pid] = result.get(pid, 0.0) + max(0.0, item.FmtValue.value.doubleValue) / (1024 * 1024)
                return result
        finally:
            pdh.PdhCloseQuery(query)
    except Exception:
        return None
    return None


_memory_state = {"baseline": None, "miner": 0.0}


def detect_ai_gpu_usage(conf, miner_running=None):
    """AI first: pause only when a model server is running and the GPU memory not
    used by SRBMiner exceeds AI_MODEL_VRAM_THRESHOLD_MB (default 4096 MiB)."""
    thresh = parse_memory_mb(conf.get("AI_MODEL_VRAM_THRESHOLD_MB") or DEFAULT_AI_MODEL_VRAM_MB)
    if thresh is None or thresh <= 0:
        thresh = DEFAULT_AI_MODEL_VRAM_MB
    ai_names = model_server_names(conf)

    rc, out, _ = _run_smi([
        "--query-compute-apps=pid,process_name,used_gpu_memory",
        "--format=csv,noheader,nounits",
    ])
    procs = {}
    if rc == 0:
        for p in parse_compute_apps(out, ai_names=ai_names):
            prev = procs.get(p["pid"])
            if prev is None or prev["vram_mb"] is None:
                procs[p["pid"]] = p
    for p in query_os_processes():
        procs.setdefault(p["pid"], p)

    models = [p for p in procs.values() if _is_model_server(p["name"], ai_names)]
    miners = [p for p in procs.values() if _is_miner(p["name"])]
    running = bool(miner_running) or bool(miners)
    total = query_total_vram()

    miner_mb = 0.0
    counters = None
    if running:
        if miners and all(p["vram_mb"] is not None for p in miners):
            miner_mb = sum(p["vram_mb"] for p in miners)
        else:
            counters = windows_gpu_process_memory()
            if counters is not None and any(p["pid"] in counters for p in miners):
                miner_mb = sum(counters.get(p["pid"], 0.0) for p in miners)
            elif counters is not None and not miners:
                # Miner process exists but Windows has not attributed any GPU memory yet.
                miner_mb = 0.0
            elif not models and total is not None and _memory_state["baseline"] is not None:
                miner_mb = max(0.0, total - _memory_state["baseline"])
            else:
                miner_mb = _memory_state["miner"]
        _memory_state["miner"] = miner_mb
    else:
        _memory_state["miner"] = 0.0
        if total is not None:
            _memory_state["baseline"] = total

    non_miner = max(0.0, total - miner_mb) if total is not None else None
    active = bool(models) and non_miner is not None and non_miner > thresh

    model_mem = {}
    if models:
        if counters is None and any(p["vram_mb"] is None for p in models):
            counters = windows_gpu_process_memory()
        for p in models:
            v = p["vram_mb"]
            if v is None and counters is not None:
                v = counters.get(p["pid"])
            model_mem[p["pid"]] = v
        if non_miner is None:
            known = [v for v in model_mem.values() if v is not None]
            if known:
                non_miner = sum(known)
                active = non_miner > thresh

    reported = []
    if active:
        for p in models:
            v = model_mem.get(p["pid"])
            reported.append({"pid": p["pid"], "name": p["name"],
                             "vram_mb": int(round(v)) if v is not None else None})
    summary = [
        f"{p['name']} ({p['vram_mb']} MB)" if p["vram_mb"] is not None else p["name"]
        for p in reported
    ]
    return {
        "active": active,
        "processes": reported,
        "summary": summary,
        "total_vram_mb": int(round(total)) if total is not None else None,
        "miner_vram_mb": int(round(miner_mb)),
        "non_miner_vram_mb": int(round(non_miner)) if non_miner is not None else None,
        "threshold_mb": int(round(thresh)),
    }
