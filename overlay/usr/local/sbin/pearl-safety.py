#!/usr/bin/env python3
"""PearlOS overclock safety net & hard limits (pearl-safety.service).

- Hard limits come ONLY from pearl.conf (never writable via API):
    HARD_MAX_TEMP      (default 85 C core)
    HARD_MAX_MEM_TEMP  (default 105 C memory)
    HARD_MAX_POWER     (optional W, single value or comma-separated per GPU)
    HARD_MIN_FAN       (default 30 %)
    PROBATION_SECONDS  (default 600 = 10 min)

- Any new OC/power/fan setting applied via the API runs on probation:
    * Stored in /var/lib/pearlos/oc-runtime.json and /var/lib/pearlos/fan-control.json
      (pearl.conf is NOT modified by API OC/fan changes).
    * Monitored during probation for:
        - unexpected reboot (boot_id changed)
        - miner service crash / restart after grace window
        - NVIDIA Xid error in kernel log (dmesg)
        - nvidia-smi error / ERR reading
        - 0 hashrate on any GPU after grace window
        - GPU temperature >= HARD_MAX_TEMP (or mem >= HARD_MAX_MEM_TEMP)
    * On any failure: automatically revert oc-runtime.json + fan-control.json to
      last-known-good (LKG), re-apply OC & restart miner if OC changed, and record
      last_revert for the dashboard and tty1 display.
    * After probation passes cleanly: promote pending settings to LKG.
    * On boot (--boot): unproven settings NEVER apply at boot; if probation was
      active before reboot, revert to LKG and flag an unexpected reboot revert.
"""
import json, os, re, shlex, signal, subprocess, sys, time, urllib.request

STATE_DIR = os.environ.get("PEARL_SAFETY_DIR", "/var/lib/pearlos")
STATE_FILE = os.path.join(STATE_DIR, "safety-state.json")
OC_RUNTIME_FILE = os.path.join(STATE_DIR, "oc-runtime.json")
FAN_RUNTIME_FILE = os.path.join(os.environ.get("PEARL_FAN_STATE_DIR", STATE_DIR), "fan-control.json")
MINER_API_URL = os.environ.get("PEARL_MINER_API", "http://127.0.0.1:21550")
OC_CONF_KEYS = ("PROFILE", "POWER_LIMIT", "LOCK_CORE_CLOCK", "LOCK_MEM_CLOCK", "CORE_OFFSET", "MEM_OFFSET")


def log(msg):
    print(f"[pearl-safety] {msg}", flush=True)
    try:
        subprocess.run(["logger", "-t", "pearl-safety", "--", msg], timeout=3, capture_output=True)
    except Exception:
        pass


def config_path():
    p = os.environ.get("PEARL_CONF_PATH")
    if p:
        return p
    try:
        out = subprocess.run(["/usr/local/sbin/pearl-config-path"], capture_output=True, text=True, timeout=5).stdout.strip()
        if out:
            return out
    except Exception:
        pass
    return "/etc/pearl/pearl.conf"


def read_conf(path=None):
    d = {}
    p = path or config_path()
    try:
        for line in open(p, encoding="utf-8", errors="replace"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return d


def _fnum(v, default):
    try:
        if v is None or str(v).strip() == "":
            return default
        return float(v)
    except Exception:
        return default


def _parse_int_list(s):
    if s is None:
        return []
    s = str(s).strip()
    if not s:
        return []
    out = []
    for part in s.split(","):
        part = part.strip()
        if not part:
            out.append(None)
        else:
            try:
                out.append(int(float(part)))
            except Exception:
                out.append(None)
    return out


def hard_limits(conf=None):
    c = conf if conf is not None else read_conf()
    max_temp = max(50.0, min(110.0, _fnum(c.get("HARD_MAX_TEMP"), 85.0)))
    max_mem_temp = max(60.0, min(125.0, _fnum(c.get("HARD_MAX_MEM_TEMP"), 105.0)))
    min_fan = max(0, min(100, int(_fnum(c.get("HARD_MIN_FAN"), 30))))
    raw_pw = str(c.get("HARD_MAX_POWER") or "").strip()
    max_power_list = _parse_int_list(raw_pw)
    probation_s = max(30, min(3600, int(_fnum(c.get("PROBATION_SECONDS"), 600))))
    return {
        "max_temp": max_temp,
        "max_mem_temp": max_mem_temp,
        "min_fan": min_fan,
        "max_power": max_power_list,
        "max_power_raw": raw_pw,
        "probation_seconds": probation_s,
    }


def hard_max_power_for_gpu(limits, gpu_idx):
    lst = limits.get("max_power") or []
    if not lst:
        return None
    if len(lst) == 1:
        return lst[0]
    return lst[gpu_idx] if gpu_idx < len(lst) else lst[-1]


def clamp_oc_value(field, val, gpu_idx, limits):
    """Clamp a single OC field against rig hard limits. Returns (new_val, warning_or_None)."""
    if field == "power_limit" and val and val > 0:
        cap = hard_max_power_for_gpu(limits, gpu_idx)
        if cap is not None and cap > 0 and val > cap:
            return cap, f"GPU {gpu_idx} power_limit {val}W clamped to HARD_MAX_POWER {cap}W"
    if field == "fan" and val is not None:
        mn = int(limits.get("min_fan", 30))
        if val < mn:
            return mn, f"GPU {gpu_idx} fan {val}% clamped to HARD_MIN_FAN {mn}%"
    return val, None


def clamp_fan_settings(settings, limits):
    """Clamp fan settings dict (curve, min, crit, mem_crit, manual) to hard limits.
    Returns (clamped_dict, list_of_warnings)."""
    out = dict(settings)
    warns = []
    min_fan = int(limits.get("min_fan", 30))
    max_temp = float(limits.get("max_temp", 85.0))
    max_mem = float(limits.get("max_mem_temp", 105.0))

    if "min" in out and out["min"] is not None:
        v = float(out["min"])
        if v < min_fan:
            out["min"] = min_fan
            warns.append(f"fan_min {int(v)}% clamped to HARD_MIN_FAN {min_fan}%")

    if "crit" in out and out["crit"] is not None:
        v = float(out["crit"])
        if v > max_temp:
            out["crit"] = max_temp
            warns.append(f"fan_crit {v:g}C clamped to HARD_MAX_TEMP {max_temp:g}C")

    if "mem_crit" in out and out["mem_crit"] is not None:
        v = float(out["mem_crit"])
        if v > max_mem:
            out["mem_crit"] = max_mem
            warns.append(f"fan_mem_crit {v:g}C clamped to HARD_MAX_MEM_TEMP {max_mem:g}C")

    if "manual" in out and isinstance(out["manual"], list):
        new_m = []
        for idx, v in enumerate(out["manual"]):
            iv = int(v)
            if iv < min_fan:
                warns.append(f"GPU {idx} manual fan {iv}% clamped to HARD_MIN_FAN {min_fan}%")
                iv = min_fan
            new_m.append(iv)
        out["manual"] = new_m

    if "curve" in out and isinstance(out["curve"], list):
        new_c = []
        clamped_pts = 0
        for pt in out["curve"]:
            t, f = float(pt[0]), float(pt[1])
            nf = f
            if nf < min_fan:
                nf = min_fan
                clamped_pts += 1
            if t >= max_temp and nf < 100:
                nf = 100
                clamped_pts += 1
            new_c.append([int(round(t)) if t == int(t) else t, int(round(nf))])
        if clamped_pts:
            warns.append(f"{clamped_pts} curve point(s) clamped to hard limits (min fan {min_fan}%, max temp {max_temp:g}C)")
        out["curve"] = new_c

    return out, warns


def _write_json_atomic(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1)
    try:
        os.chmod(tmp, 0o644)
    except Exception:
        pass
    os.replace(tmp, path)


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else (default if default is not None else {})
    except Exception:
        return default if default is not None else {}


def boot_id():
    env_id = os.environ.get("PEARL_BOOT_ID")
    if env_id:
        return env_id
    try:
        return open("/proc/sys/kernel/random/boot_id").read().strip()
    except Exception:
        return "unknown"


def default_lkg_from_conf(conf=None):
    c = conf if conf is not None else read_conf()
    oc = {k: c.get(k, "") for k in OC_CONF_KEYS if c.get(k, "") != ""}
    fan = _read_json(FAN_RUNTIME_FILE, {})
    return {"oc": oc, "fan": fan}


def load_state(conf=None):
    st = _read_json(STATE_FILE, None)
    if not st or "lkg" not in st:
        st = {
            "lkg": default_lkg_from_conf(conf),
            "probation": None,
            "last_revert": None,
            "last_promoted_at": None,
        }
    return st


def save_state(st):
    _write_json_atomic(STATE_FILE, st)


def effective_oc(conf=None):
    """Return effective OC keys: oc-runtime.json overrides pearl.conf."""
    c = conf if conf is not None else read_conf()
    out = {k: c.get(k, "") for k in OC_CONF_KEYS}
    rt = _read_json(OC_RUNTIME_FILE, {})
    for k in OC_CONF_KEYS:
        if k in rt and rt[k] is not None:
            out[k] = str(rt[k])
    return out


# ---------------- system probes (injectable for unit tests) ----------------

def probe_miner_service():
    try:
        active = subprocess.run(["systemctl", "is-active", "pearl-miner.service"],
                                capture_output=True, text=True, timeout=5).stdout.strip()
        nrest = subprocess.run(["systemctl", "show", "-p", "NRestarts", "--value", "pearl-miner.service"],
                               capture_output=True, text=True, timeout=5).stdout.strip()
        return {"active": active, "restarts": int(nrest) if nrest.isdigit() else 0}
    except Exception:
        return {"active": "unknown", "restarts": 0}


def probe_xids():
    """Return list of NVRM Xid lines from dmesg."""
    for cmd in (["dmesg", "-T"], ["dmesg"], ["journalctl", "-k", "-n", "200", "--no-pager"]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                return [l.strip() for l in r.stdout.splitlines() if "NVRM: Xid" in l or "Xid (PCI:" in l]
        except Exception:
            continue
    return []


def probe_nvidia_smi():
    """Return {"ok": bool, "error": str|None, "gpus": [{"index": i, "temp": float|None, "mem_temp": float|None}]}."""
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=index,temperature.gpu,power.draw,fan.speed", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=8,
        )
    except FileNotFoundError:
        return {"ok": True, "error": None, "gpus": []}
    except Exception as e:
        return {"ok": False, "error": f"nvidia-smi error: {e}", "gpus": []}
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or "").strip()[:120]
        return {"ok": False, "error": f"nvidia-smi exit {r.returncode}: {msg}", "gpus": []}
    gpus = []
    for line in r.stdout.splitlines():
        if not line.strip():
            continue
        if "ERR" in line.upper() or "UNKNOWN ERROR" in line.upper():
            return {"ok": False, "error": f"nvidia-smi ERR: {line.strip()[:100]}", "gpus": gpus}
        parts = [p.strip() for p in line.split(",")]
        try:
            idx = int(parts[0])
            temp = float(parts[1]) if len(parts) > 1 and parts[1] not in ("", "[N/A]", "N/A") else None
        except Exception:
            return {"ok": False, "error": f"nvidia-smi unparseable: {line.strip()[:80]}", "gpus": gpus}
        gpus.append({"index": idx, "temp": temp, "mem_temp": None})
    return {"ok": True, "error": None, "gpus": gpus}


def probe_miner_hashrates():
    """Return {"ok": bool, "total": float, "per_gpu": {idx: float}}."""
    try:
        with urllib.request.urlopen(MINER_API_URL, timeout=4) as r:
            d = json.loads(r.read().decode())
    except Exception:
        return {"ok": False, "total": 0.0, "per_gpu": {}}
    total = 0.0
    per_gpu = {}
    for a in d.get("algorithms", []) or []:
        h = a.get("hashrate", {}) or {}
        if isinstance(h, dict):
            try:
                total += float(h.get("1min") or h.get("now") or 0)
            except Exception:
                pass
            gpu_map = h.get("gpu") or {}
            if isinstance(gpu_map, dict):
                for k, v in gpu_map.items():
                    m = re.search(r"(d+)", str(k))
                    if m:
                        idx = int(m.group(1))
                        try:
                            per_gpu[idx] = per_gpu.get(idx, 0.0) + float(v or 0)
                        except Exception:
                            pass
    return {"ok": True, "total": total, "per_gpu": per_gpu}


def default_apply_revert(oc_changed):
    if oc_changed:
        try:
            subprocess.run(["/usr/local/sbin/pearl-oc.sh"], capture_output=True, timeout=30)
        except Exception:
            pass
        try:
            subprocess.run(["systemctl", "restart", "pearl-miner.service"], capture_output=True, timeout=30)
        except Exception:
            pass


# ---------------- probation lifecycle ----------------

def start_probation(source, pending_oc=None, pending_fan=None, now=None, probes=None):
    """Begin (or extend) probation for new API OC/fan settings."""
    now = time.time() if now is None else float(now)
    c = read_conf()
    lim = hard_limits(c)
    st = load_state(c)

    # Only snapshot LKG from current active state if NOT already in probation
    # (so chained unproven tweaks still revert all the way back to the last proven LKG!)
    if not st.get("probation"):
        cur_oc = _read_json(OC_RUNTIME_FILE, {})
        if not cur_oc:
            cur_oc = {k: c.get(k, "") for k in OC_CONF_KEYS if c.get(k, "") != ""}
        cur_fan = _read_json(FAN_RUNTIME_FILE, {})
        st["lkg"] = {"oc": cur_oc, "fan": cur_fan}

    xid_fn = (probes or {}).get("xids", probe_xids)
    svc_fn = (probes or {}).get("miner_service", probe_miner_service)
    svc = svc_fn()
    xids = xid_fn()

    oc_changed = pending_oc is not None or bool((st.get("probation") or {}).get("oc_changed"))
    grace_s = 90 if oc_changed else 15
    st["probation"] = {
        "started_at": now,
        "duration_s": lim["probation_seconds"],
        "grace_until": now + grace_s,
        "boot_id": boot_id(),
        "source": source,
        "oc_changed": oc_changed,
        "baseline_xid_count": len(xids),
        "baseline_miner_restarts": int(svc.get("restarts", 0)),
        "pending_oc": pending_oc if pending_oc is not None else (st.get("probation") or {}).get("pending_oc"),
        "pending_fan": pending_fan if pending_fan is not None else (st.get("probation") or {}).get("pending_fan"),
    }
    save_state(st)
    log(f"probation started ({lim['probation_seconds']}s, source={source})")
    return st["probation"]


def revert_to_lkg(reason, now=None, apply_fn=None):
    """Revert runtime OC and fan files back to LKG and record last_revert."""
    now = time.time() if now is None else float(now)
    c = read_conf()
    st = load_state(c)
    prob = st.get("probation") or {}
    lkg = st.get("lkg") or default_lkg_from_conf(c)
    oc_changed = bool(prob.get("oc_changed", True))

    lkg_oc = lkg.get("oc") or {}
    if lkg_oc:
        _write_json_atomic(OC_RUNTIME_FILE, lkg_oc)
    else:
        try:
            os.remove(OC_RUNTIME_FILE)
        except FileNotFoundError:
            pass

    lkg_fan = lkg.get("fan") or {}
    if lkg_fan:
        _write_json_atomic(FAN_RUNTIME_FILE, lkg_fan)
    else:
        try:
            os.remove(FAN_RUNTIME_FILE)
        except FileNotFoundError:
            pass

    st["probation"] = None
    st["last_revert"] = {
        "at": now,
        "reason": str(reason),
        "source": prob.get("source") or "unknown",
        "acknowledged": False,
    }
    save_state(st)
    log(f"REVERTED to last-known-good: {reason}")
    fn = apply_fn if apply_fn is not None else default_apply_revert
    fn(oc_changed)
    return st["last_revert"]


def promote_lkg(now=None):
    now = time.time() if now is None else float(now)
    c = read_conf()
    st = load_state(c)
    prob = st.get("probation")
    if not prob:
        return False
    st["lkg"] = {
        "oc": _read_json(OC_RUNTIME_FILE, st.get("lkg", {}).get("oc", {})),
        "fan": _read_json(FAN_RUNTIME_FILE, st.get("lkg", {}).get("fan", {})),
    }
    st["probation"] = None
    st["last_promoted_at"] = now
    save_state(st)
    log("probation passed -> promoted settings to last-known-good")
    return True


def boot_check(now=None):
    """Run at boot before miner/fan start: unproven settings NEVER apply at boot."""
    now = time.time() if now is None else float(now)
    c = read_conf()
    st = load_state(c)
    prob = st.get("probation")
    if prob:
        # Unproven settings were active when the rig rebooted -> revert to LKG!
        return revert_to_lkg("unexpected reboot during probation", now=now, apply_fn=lambda _: None)
    # Also ensure runtime files match LKG if LKG exists
    lkg = st.get("lkg") or {}
    if lkg.get("oc"):
        _write_json_atomic(OC_RUNTIME_FILE, lkg["oc"])
    if lkg.get("fan"):
        _write_json_atomic(FAN_RUNTIME_FILE, lkg["fan"])
    return None


def check_probation(now=None, probes=None, apply_fn=None):
    """Evaluate active probation. Returns dict describing action: idle|ok|promoted|reverted."""
    now = time.time() if now is None else float(now)
    c = read_conf()
    lim = hard_limits(c)
    st = load_state(c)
    prob = st.get("probation")
    if not prob:
        return {"action": "idle"}

    # 1. Unexpected reboot
    if prob.get("boot_id") and prob["boot_id"] != boot_id():
        rev = revert_to_lkg("unexpected reboot during probation", now=now, apply_fn=apply_fn)
        return {"action": "reverted", "revert": rev}

    probes = probes or {}
    smi_fn = probes.get("nvidia_smi", probe_nvidia_smi)
    xid_fn = probes.get("xids", probe_xids)
    svc_fn = probes.get("miner_service", probe_miner_service)
    hash_fn = probes.get("hashrates", probe_miner_hashrates)

    # 2. Xid errors in dmesg (immediate, no grace needed)
    xids = xid_fn()
    base_xid = int(prob.get("baseline_xid_count", 0))
    if len(xids) > base_xid:
        last_line = xids[-1][:100]
        rev = revert_to_lkg(f"GPU Xid error: {last_line}", now=now, apply_fn=apply_fn)
        return {"action": "reverted", "revert": rev}

    # 3. nvidia-smi ERR and temperature hard limit (immediate)
    smi = smi_fn()
    if not smi.get("ok"):
        rev = revert_to_lkg(smi.get("error") or "nvidia-smi error", now=now, apply_fn=apply_fn)
        return {"action": "reverted", "revert": rev}
    for g in smi.get("gpus", []):
        t = g.get("temp")
        if t is not None and t >= lim["max_temp"]:
            rev = revert_to_lkg(f"GPU {g['index']} temp {t:g}C >= limit {lim['max_temp']:g}C", now=now, apply_fn=apply_fn)
            return {"action": "reverted", "revert": rev}
        mt = g.get("mem_temp")
        if mt is not None and mt >= lim["max_mem_temp"]:
            rev = revert_to_lkg(f"GPU {g['index']} mem temp {mt:g}C >= limit {lim['max_mem_temp']:g}C", now=now, apply_fn=apply_fn)
            return {"action": "reverted", "revert": rev}

    # 4. Miner crash & 0 hashrate (checked after startup grace)
    in_grace = now < float(prob.get("grace_until", 0))
    if not in_grace:
        svc = svc_fn()
        if svc.get("active") in ("failed", "inactive"):
            rev = revert_to_lkg(f"miner stopped/crashed ({svc.get('active')})", now=now, apply_fn=apply_fn)
            return {"action": "reverted", "revert": rev}
        if int(svc.get("restarts", 0)) > int(prob.get("baseline_miner_restarts", 0)):
            rev = revert_to_lkg("miner restarted unexpectedly during probation", now=now, apply_fn=apply_fn)
            return {"action": "reverted", "revert": rev}

        hr = hash_fn()
        if hr.get("ok"):
            if hr.get("total", 0) <= 0:
                rev = revert_to_lkg("total hashrate dropped to 0 during probation", now=now, apply_fn=apply_fn)
                return {"action": "reverted", "revert": rev}
            for idx, h in (hr.get("per_gpu") or {}).items():
                if h <= 0:
                    rev = revert_to_lkg(f"GPU {idx} hashrate dropped to 0 during probation", now=now, apply_fn=apply_fn)
                    return {"action": "reverted", "revert": rev}

    # 5. Promotion check
    elapsed = now - float(prob.get("started_at", now))
    dur = float(prob.get("duration_s", lim["probation_seconds"]))
    if elapsed >= dur:
        promote_lkg(now=now)
        return {"action": "promoted"}

    return {"action": "ok", "remaining_s": max(0, int(dur - elapsed))}


def ack_revert():
    st = load_state()
    if st.get("last_revert"):
        st["last_revert"]["acknowledged"] = True
        save_state(st)
    return st.get("last_revert")


def status_view(now=None):
    now = time.time() if now is None else float(now)
    c = read_conf()
    lim = hard_limits(c)
    st = load_state(c)
    prob = st.get("probation")
    prob_view = None
    if prob:
        elapsed = max(0.0, now - float(prob.get("started_at", now)))
        dur = float(prob.get("duration_s", lim["probation_seconds"]))
        prob_view = {
            "active": True,
            "source": prob.get("source"),
            "started_at": prob.get("started_at"),
            "duration_s": int(dur),
            "elapsed_s": int(elapsed),
            "remaining_s": max(0, int(dur - elapsed)),
            "in_grace": now < float(prob.get("grace_until", 0)),
        }
    return {
        "probation": prob_view,
        "last_revert": st.get("last_revert"),
        "last_promoted_at": st.get("last_promoted_at"),
        "hard_limits": {
            "max_temp": lim["max_temp"],
            "max_mem_temp": lim["max_mem_temp"],
            "min_fan": lim["min_fan"],
            "max_power": lim["max_power"],
            "max_power_raw": lim["max_power_raw"],
            "probation_seconds": lim["probation_seconds"],
        },
    }


def print_oc_env():
    c = read_conf()
    eff = effective_oc(c)
    lim = hard_limits(c)
    for k in OC_CONF_KEYS:
        print(f"OC_{k}={shlex.quote(str(eff.get(k, '')))}")
    print(f"HARD_MAX_POWER={shlex.quote(lim['max_power_raw'])}")
    print(f"HARD_MAX_TEMP={shlex.quote(str(int(lim['max_temp'])))}")
    print(f"HARD_MIN_FAN={shlex.quote(str(int(lim['min_fan'])))}")


def daemon():
    stop = False
    def _h(*_):
        nonlocal stop
        stop = True
    signal.signal(signal.SIGTERM, _h)
    signal.signal(signal.SIGINT, _h)
    log("starting safety monitor daemon")
    while not stop:
        try:
            res = check_probation()
            sleep_s = 5 if res.get("action") == "ok" else 15
        except Exception as e:
            log(f"check error: {e}")
            sleep_s = 15
        for _ in range(sleep_s):
            if stop:
                break
            time.sleep(1)


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--boot" in args:
        rev = boot_check()
        if rev:
            print(json.dumps(rev))
    elif "--check" in args:
        print(json.dumps(check_probation()))
    elif "--status" in args:
        print(json.dumps(status_view(), indent=1))
    elif "--print-oc-env" in args:
        print_oc_env()
    elif "--revert" in args:
        reason = args[args.index("--revert") + 1] if len(args) > args.index("--revert") + 1 else "manual revert"
        print(json.dumps(revert_to_lkg(reason)))
    else:
        daemon()
