"""NVIDIA GPU telemetry, OC control, clock reset, and AI GPU-sharing detection for Windows."""
import os
import subprocess

from pearl_common import log_event

DEFAULT_AI_PROCESS_NAMES = (
    "strata", "hermes", "llama-server", "llama", "ollama",
    "koboldcpp", "vllm", "text-generation", "comfyui",
)
DEFAULT_IGNORE_PROCESS_NAMES = ("srbminer-multi", "srbminer", "dwm", "csrss", "explorer")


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


def _effective_oc(conf, gpus, oc_override=None):
    oc = dict(oc_override or {})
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
        "power_limit": str(pl or ""),
        "lock_core_clock": str(lc or ""),
        "lock_mem_clock": str(lm or ""),
        "core_offset": str(co or ""),
        "mem_offset": str(mo or ""),
    }


def apply_oc(conf, oc_override=None):
    """Apply power limits and locked clocks via nvidia-smi, clamping to HARD_MAX_POWER."""
    gpus = query_gpus()
    if not gpus:
        return {"ok": False, "applied": [], "note": "no NVIDIA GPUs detected"}
    eff = _effective_oc(conf, gpus, oc_override)
    if eff["profile"] == "none":
        return {"ok": True, "applied": [], "effective": eff, "note": "PROFILE=none"}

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
                rc, _, err = _run_smi(["-i", str(i), "-pl", str(pl_int)])
                applied.append(f"gpu{i}:pl={pl_int}W" + ("" if rc == 0 else f"({err.strip()[:40]})"))
            except ValueError:
                pass
        lc = _nth(eff["lock_core_clock"], i)
        if lc and lc != "0":
            rc, _, err = _run_smi(["-i", str(i), "-lgc", str(int(round(float(lc))))])
            applied.append(f"gpu{i}:lgc={lc}" + ("" if rc == 0 else f"({err.strip()[:40]})"))
        lm = _nth(eff["lock_mem_clock"], i)
        if lm and lm != "0":
            rc, _, err = _run_smi(["-i", str(i), "-lmc", str(int(round(float(lm))))])
            applied.append(f"gpu{i}:lmc={lm}" + ("" if rc == 0 else f"({err.strip()[:40]})"))

    log_event("oc", "applied " + ", ".join(applied[:6]))
    return {"ok": True, "applied": applied, "effective": eff}


def reset_clocks(gpu_count=1):
    """Unlock core and memory clocks so local AI (Strata / Muse Glimmer) gets full boost."""
    for i in range(max(1, int(gpu_count or 1))):
        _run_smi(["-i", str(i), "-rgc"])
        _run_smi(["-i", str(i), "-rmc"])


def parse_compute_apps(csv_text, vram_threshold_mb=512, ai_names=DEFAULT_AI_PROCESS_NAMES, ignore_names=DEFAULT_IGNORE_PROCESS_NAMES):
    """Pure parser for nvidia-smi --query-compute-apps=pid,process_name,used_gpu_memory --format=csv,noheader,nounits."""
    active = []
    for raw in (csv_text or "").splitlines():
        line = raw.strip()
        if not line or "no running" in line.lower():
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        pid, proc_path, mem_str = parts[0], parts[1], parts[2]
        base = os.path.basename(proc_path.replace("\\", "/")).lower()
        stem = base[:-4] if base.endswith(".exe") else base
        if any(ig in stem for ig in ignore_names):
            continue
        try:
            vram = int(round(float(mem_str)))
        except ValueError:
            vram = 0
        is_named_ai = any(tok in stem for tok in ai_names)
        if is_named_ai or vram >= vram_threshold_mb:
            active.append({"pid": pid, "name": base or proc_path, "vram_mb": vram})
    return {
        "active": bool(active),
        "processes": active,
        "summary": [f"{p['name']} ({p['vram_mb']} MB)" for p in active],
    }


def detect_ai_gpu_usage(conf):
    """Detect whether Hermes / Strata / local AI or another non-miner compute workload is using the GPU."""
    try:
        thresh = int(conf.get("AI_VRAM_THRESHOLD_MB") or 512)
    except ValueError:
        thresh = 512
    extra = [x.strip().lower() for x in str(conf.get("AI_PROCESS_NAMES") or "").split(",") if x.strip()]
    ai_names = tuple(extra) if extra else DEFAULT_AI_PROCESS_NAMES
    rc, out, _ = _run_smi([
        "--query-compute-apps=pid,process_name,used_gpu_memory",
        "--format=csv,noheader,nounits",
    ])
    if rc != 0:
        return {"active": False, "processes": [], "summary": []}
    return parse_compute_apps(out, vram_threshold_mb=thresh, ai_names=ai_names)
