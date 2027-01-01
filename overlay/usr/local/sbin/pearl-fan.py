#!/usr/bin/env python3
"""PearlOS smart fan control (pearl-fan.service).

Every FAN_INTERVAL seconds (default 3) for each NVIDIA GPU:
  * read core temperature, and memory / hotspot temperature when the driver reports it
  * FAN_MODE=auto    : target = fan curve (linear interpolation), with ~3 C hysteresis,
                       ramp limiting (up immediately, down at most FAN_RAMP_DOWN % per cycle),
                       floor FAN_MIN, emergency 100 % at FAN_CRIT_TEMP (core) or FAN_CRIT_MEM_TEMP (memory)
  * FAN_MODE=manual  : fixed FAN= value(s) from pearl.conf (per GPU list allowed)
  * FAN_MODE=default : hand the fans back to the driver's own automatic control
  * fail-safe        : if temperatures cannot be read, or the service stops/crashes, fans go to 100 %

Fan speeds are set through NVML (libnvidia-ml.so.1, nvmlDeviceSetFanSpeed_v2, driver >= 520), which works
without an X server. If NVML cannot set the speed, nvidia-settings is tried as a fallback (only works when an
NVIDIA X server is running, which PearlOS normally does not have).

Settings come from pearl.conf, overridden by /var/lib/pearlos/fan-control.json (written by POST /api/fan),
so the dashboard can change mode/curve live without touching pearl.conf (the watchdog restarts the miner
when pearl.conf changes).
"""
import ctypes, json, os, signal, subprocess, sys, time

STATE_DIR = os.environ.get("PEARL_FAN_STATE_DIR", "/var/lib/pearlos")
RUNTIME_FILE = os.path.join(STATE_DIR, "fan-control.json")
STATUS_FILE = os.environ.get("PEARL_FAN_STATUS_FILE", "/run/pearl/fan-status.json")
DEFAULT_CURVE = "40:40,55:55,65:75,72:90,78:100"
MODES = ("auto", "manual", "default")


def log(msg):
    print(f"[pearl-fan] {msg}", flush=True)
    try:
        subprocess.run(["logger", "-t", "pearl-fan", "--", msg], timeout=3, capture_output=True)
    except Exception:
        pass


def config_path():
    try:
        p = subprocess.run(["/usr/local/sbin/pearl-config-path"], capture_output=True, text=True, timeout=5).stdout.strip()
        if p:
            return p
    except Exception:
        pass
    return "/etc/pearl/pearl.conf"


def read_conf():
    d = {}
    try:
        for line in open(config_path(), encoding="utf-8", errors="replace"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return d


def parse_curve(text):
    """'40:40,55:55' or [[40,40],[55,55]] -> sorted list of (temp, fan). Raises ValueError."""
    pts = []
    if isinstance(text, str):
        items = [p for p in text.replace(";", ",").split(",") if p.strip()]
        for it in items:
            if ":" not in it:
                raise ValueError(f"bad curve point '{it}' (use temp:fan)")
            a, b = it.split(":", 1)
            pts.append((float(a), float(b)))
    elif isinstance(text, list):
        for it in text:
            if not isinstance(it, (list, tuple)) or len(it) != 2:
                raise ValueError("curve points must be [temp, fan]")
            pts.append((float(it[0]), float(it[1])))
    else:
        raise ValueError("bad curve")
    if len(pts) < 2 or len(pts) > 10:
        raise ValueError("curve needs 2-10 points")
    for t, f in pts:
        if not (0 <= t <= 120) or not (0 <= f <= 100):
            raise ValueError("curve temps must be 0-120 and fan 0-100")
    pts.sort()
    for (t0, _), (t1, _) in zip(pts, pts[1:]):
        if t1 == t0:
            raise ValueError("curve temps must be different")
    return [(int(round(t)), int(round(f))) for t, f in pts]

def curve_text(pts):
    return ",".join(f"{t}:{f}" for t, f in pts)


def interpolate(pts, temp):
    if temp <= pts[0][0]:
        return float(pts[0][1])
    if temp >= pts[-1][0]:
        return float(pts[-1][1])
    for (t0, f0), (t1, f1) in zip(pts, pts[1:]):
        if t0 <= temp <= t1:
            return f0 + (f1 - f0) * (temp - t0) / float(t1 - t0)
    return float(pts[-1][1])


def num(v, default):
    try:
        return float(v)
    except Exception:
        return default


class GpuFanState:
    """Per-GPU controller state: hysteresis reference temperature and last applied target."""
    def __init__(self):
        self.ref_temp = None
        self.applied = None
        self.emergency = False


def compute_target(st, temp, pts, fan_min, crit, ramp_down=5.0, hyst=3.0, mem_temp=None, mem_crit=None):
    """Return (target_percent, emergency_bool). temp None -> fail-safe 100."""
    if temp is None:
        st.applied = 100.0
        return 100.0, True
    emergency = temp >= crit or (mem_temp is not None and mem_crit is not None and mem_temp >= mem_crit)
    if emergency:
        st.emergency = True
        st.ref_temp = temp
        st.applied = 100.0
        return 100.0, True
    # hysteresis: follow rising temps at once; follow falling temps only after a drop of >= hyst
    if st.ref_temp is None or st.emergency or temp >= st.ref_temp or temp <= st.ref_temp - hyst:
        st.ref_temp = temp
    st.emergency = False
    want = max(float(fan_min), interpolate(pts, st.ref_temp))
    if st.applied is None or want >= st.applied:
        new = want                      # up fast
    else:
        new = max(want, st.applied - ramp_down)   # down slowly
    new = max(float(fan_min), min(100.0, new))
    st.applied = new
    return new, False


def load_settings():
    c = read_conf()
    rt = {}
    try:
        with open(RUNTIME_FILE) as f:
            rt = json.load(f) or {}
    except Exception:
        rt = {}
    alias = {"FAN_MODE": "mode", "FAN_CURVE": "curve", "FAN_MIN": "min", "FAN_CRIT_TEMP": "crit",
             "FAN_CRIT_MEM_TEMP": "mem_crit"}
    def pick(key, default):
        a = alias.get(key)
        if a and a in rt and rt[a] not in (None, ""):
            return rt[a]
        if key.lower() in rt and rt[key.lower()] not in (None, ""):
            return rt[key.lower()]
        v = c.get(key, "")
        return v if v != "" else default
    mode = str(pick("FAN_MODE", "auto")).strip().lower()
    if mode not in MODES:
        mode = "auto"
    curve_raw = pick("FAN_CURVE", DEFAULT_CURVE)
    try:
        curve = parse_curve(curve_raw)
        curve_error = None
    except Exception as e:
        curve = parse_curve(DEFAULT_CURVE)
        curve_error = f"bad FAN_CURVE ({e}); using default"
    hard_min_fan = max(0.0, min(100.0, num(c.get("HARD_MIN_FAN", 30), 30)))
    hard_max_temp = max(50.0, min(110.0, num(c.get("HARD_MAX_TEMP", 85), 85)))
    hard_max_mem = max(60.0, min(125.0, num(c.get("HARD_MAX_MEM_TEMP", 105), 105)))
    fan_min = max(hard_min_fan, min(100.0, num(pick("FAN_MIN", 40), 40)))
    crit = min(hard_max_temp, num(pick("FAN_CRIT_TEMP", 80), 80))
    mem_crit = min(hard_max_mem, num(pick("FAN_CRIT_MEM_TEMP", 100), 100))
    curve = [(t, max(hard_min_fan, 100.0 if t >= hard_max_temp else f)) for t, f in curve]
    hyst = max(0.0, num(pick("FAN_HYSTERESIS", 3), 3))
    ramp = max(1.0, num(pick("FAN_RAMP_DOWN", 5), 5))
    per_gpu_curve = {}
    for k, v in list(c.items()) + [(k.upper(), v) for k, v in rt.items()]:
        if k.startswith("FAN_CURVE_GPU") and v:
            try:
                per_gpu_curve[int(k[len("FAN_CURVE_GPU"):])] = parse_curve(v)
            except Exception:
                pass
    manual = [x.strip() for x in str(c.get("FAN", "")).split(",")] if c.get("FAN") else []
    if isinstance(rt.get("manual"), list):
        manual = [str(max(int(hard_min_fan), int(float(x)))) if str(x).strip() else "" for x in rt["manual"]]
    elif manual:
        manual = [str(max(int(hard_min_fan), int(float(x)))) if x.strip() else "" for x in manual]
    return {"mode": mode, "curve": curve, "curve_error": curve_error, "fan_min": fan_min, "crit": crit,
            "mem_crit": mem_crit, "hyst": hyst, "ramp": ramp, "per_gpu_curve": per_gpu_curve, "manual": manual,
            "interval": max(1.0, num(c.get("FAN_INTERVAL", 3), 3)), "source": "runtime" if rt else "pearl.conf"}


# ---------------------------------------------------------------- GPU access
class Nvml:
    """Minimal NVML wrapper through ctypes (no pynvml needed)."""
    NVML_TEMPERATURE_GPU = 0
    NVML_FI_DEV_MEMORY_TEMP = 82

    class FieldValue(ctypes.Structure):
        _fields_ = [("fieldId", ctypes.c_uint), ("scopeId", ctypes.c_uint), ("timestamp", ctypes.c_longlong),
                    ("latencyUsec", ctypes.c_longlong), ("valueType", ctypes.c_uint), ("nvmlReturn", ctypes.c_uint),
                    ("value", ctypes.c_ulonglong)]

    def __init__(self):
        self.lib = None
        self.ok = False
        self.handles = []
        self.error = None
        try:
            self.lib = ctypes.CDLL("libnvidia-ml.so.1")
            rc = self.lib.nvmlInit_v2()
            if rc != 0:
                raise RuntimeError(f"nvmlInit failed ({rc})")
            n = ctypes.c_uint()
            self.lib.nvmlDeviceGetCount_v2(ctypes.byref(n))
            for i in range(n.value):
                h = ctypes.c_void_p()
                self.lib.nvmlDeviceGetHandleByIndex_v2(ctypes.c_uint(i), ctypes.byref(h))
                self.handles.append(h)
            self.ok = True
        except Exception as e:
            self.error = str(e)

    def count(self):
        return len(self.handles)

    def core_temp(self, i):
        t = ctypes.c_uint()
        if self.lib.nvmlDeviceGetTemperature(self.handles[i], self.NVML_TEMPERATURE_GPU, ctypes.byref(t)) == 0:
            return float(t.value)
        return None

    def mem_temp(self, i):
        try:
            fv = self.FieldValue()
            fv.fieldId = self.NVML_FI_DEV_MEMORY_TEMP
            if self.lib.nvmlDeviceGetFieldValues(self.handles[i], 1, ctypes.byref(fv)) == 0 and fv.nvmlReturn == 0:
                v = fv.value & 0xFFFFFFFF
                if 0 < v < 200:
                    return float(v)
        except Exception:
            pass
        return None

    def fan_count(self, i):
        n = ctypes.c_uint()
        try:
            if self.lib.nvmlDeviceGetNumFans(self.handles[i], ctypes.byref(n)) == 0 and n.value > 0:
                return n.value
        except Exception:
            pass
        return 1

    def fan_speed(self, i):
        s = ctypes.c_uint()
        try:
            if self.lib.nvmlDeviceGetFanSpeed_v2(self.handles[i], 0, ctypes.byref(s)) == 0:
                return float(s.value)
        except Exception:
            pass
        if self.lib.nvmlDeviceGetFanSpeed(self.handles[i], ctypes.byref(s)) == 0:
            return float(s.value)
        return None

    def set_fan(self, i, pct):
        pct = int(round(max(0, min(100, pct))))
        last = -1
        for f in range(self.fan_count(i)):
            try:
                last = self.lib.nvmlDeviceSetFanSpeed_v2(self.handles[i], ctypes.c_uint(f), ctypes.c_uint(pct))
            except AttributeError:
                return False, "nvmlDeviceSetFanSpeed_v2 not available (driver < 520)"
            if last != 0:
                return False, f"nvmlDeviceSetFanSpeed_v2 returned {last}"
        return True, ""

    def set_default(self, i):
        try:
            for f in range(self.fan_count(i)):
                rc = self.lib.nvmlDeviceSetDefaultFanSpeed_v2(self.handles[i], ctypes.c_uint(f))
                if rc != 0:
                    return False, f"nvmlDeviceSetDefaultFanSpeed_v2 returned {rc}"
            return True, ""
        except AttributeError:
            return False, "nvmlDeviceSetDefaultFanSpeed_v2 not available"


class SmiFallback:
    """Read-only fallback through nvidia-smi when NVML cannot be loaded."""
    def __init__(self):
        self.rows = []

    def refresh(self):
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=index,temperature.gpu,fan.speed", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=10).stdout
        except Exception:
            out = ""
        rows = []
        for line in out.strip().splitlines():
            p = [x.strip() for x in line.split(",")]
            if len(p) >= 3 and p[0].isdigit():
                rows.append(p)
        self.rows = rows

    def count(self):
        self.refresh()
        return len(self.rows)

    def _get(self, i, k):
        try:
            return float(self.rows[i][k])
        except Exception:
            return None

    def core_temp(self, i):
        return self._get(i, 1)

    def mem_temp(self, i):
        return None

    def fan_speed(self, i):
        return self._get(i, 2)


def nvidia_settings_set(i, pct):
    if not os.environ.get("DISPLAY") and not os.path.exists("/tmp/.X11-unix/X0"):
        return False, "nvidia-settings needs an NVIDIA X server (none running)"
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    try:
        r = subprocess.run(["nvidia-settings", "-a", f"[gpu:{i}]/GPUFanControlState=1",
                            "-a", f"[fan:{i}]/GPUTargetFanSpeed={int(round(pct))}"],
                           capture_output=True, text=True, timeout=10, env=env)
        return r.returncode == 0, r.stderr.strip()[:200]
    except Exception as e:
        return False, str(e)


class Controller:
    def __init__(self, gpu=None):
        self.nvml = gpu if gpu is not None else Nvml()
        self.smi = None
        if not self.nvml.ok:
            log(f"NVML unavailable ({self.nvml.error}); reading temps with nvidia-smi")
            self.smi = SmiFallback()
        self.states = {}
        self.method = "nvml"
        self.default_done = False
        self.last_error = ""

    def gpu(self):
        return self.nvml if self.smi is None else self.smi

    def set_fan(self, i, pct):
        if self.smi is None:
            ok, err = self.nvml.set_fan(i, pct)
            if ok:
                self.method = "nvml"
                return True, ""
        else:
            err = "NVML unavailable"
        ok2, err2 = nvidia_settings_set(i, pct)
        if ok2:
            self.method = "nvidia-settings"
            return True, ""
        return False, f"{err}; fallback: {err2}"

    def set_default(self, i):
        if self.smi is None:
            return self.nvml.set_default(i)
        return False, "NVML unavailable"

    def failsafe(self, reason):
        g = self.gpu()
        n = g.count()
        for i in range(n):
            self.set_fan(i, 100)
        self.write_status({"failsafe": True, "reason": reason, "gpus": []})

    def write_status(self, d):
        d["time"] = time.time()
        d["method"] = self.method
        try:
            os.makedirs(os.path.dirname(STATUS_FILE), exist_ok=True)
            tmp = STATUS_FILE + ".tmp"
            with open(tmp, "w") as f:
                json.dump(d, f)
            os.chmod(tmp, 0o644)
            os.replace(tmp, STATUS_FILE)
        except Exception:
            pass

    def cycle(self):
        s = load_settings()
        g = self.gpu()
        n = g.count()
        out = []
        failsafe = False
        reason = ""
        if n == 0:
            failsafe = True
            reason = "no NVIDIA GPUs detected"
        mode = s["mode"]
        if mode != "default":
            self.default_done = False
        for i in range(n):
            st = self.states.setdefault(i, GpuFanState())
            temp = g.core_temp(i)
            mem = g.mem_temp(i)
            actual = g.fan_speed(i)
            target = None
            emerg = False
            ok, err = True, ""
            if mode == "default":
                if not self.default_done:
                    ok, err = self.set_default(i)
                target = None
            elif mode == "manual":
                mv = None
                if s["manual"]:
                    raw = s["manual"][i] if len(s["manual"]) > 1 and i < len(s["manual"]) else s["manual"][0]
                    mv = num(raw, None)
                if temp is not None and (temp >= s["crit"] or (mem is not None and mem >= s["mem_crit"])):
                    target, emerg = 100.0, True
                elif mv is not None and mv > 0:
                    target = max(0.0, min(100.0, mv))
                if target is not None:
                    ok, err = self.set_fan(i, target)
                st.applied = target
            else:  # auto
                pts = s["per_gpu_curve"].get(i, s["curve"])
                target, emerg = compute_target(st, temp, pts, s["fan_min"], s["crit"], s["ramp"], s["hyst"], mem, s["mem_crit"])
                if temp is None:
                    failsafe = True
                    reason = f"GPU {i}: temperature unreadable"
                ok, err = self.set_fan(i, target)
            if not ok:
                self.last_error = err
                if mode != "default":
                    failsafe = True
                    reason = f"GPU {i}: cannot set fan speed ({err})"
            out.append({"index": i, "temp": temp, "mem_temp": mem, "target": None if target is None else round(target),
                        "actual": actual, "emergency": emerg, "set_ok": ok})
        if mode == "default":
            self.default_done = True
        self.write_status({"failsafe": failsafe, "reason": reason, "mode": mode, "curve": curve_text(s["curve"]),
                           "fan_min": s["fan_min"], "crit": s["crit"], "mem_crit": s["mem_crit"],
                           "curve_error": s["curve_error"], "settings_source": s["source"], "gpus": out})
        return s["interval"]


RUN = {"go": True}

def _stop(signum, frame):
    RUN["go"] = False


def main():
    if "--failsafe" in sys.argv:
        c = Controller()
        c.failsafe("fan service stopped")
        return
    if "--once" in sys.argv:
        c = Controller()
        c.cycle()
        try:
            print(open(STATUS_FILE).read())
        except Exception:
            pass
        return
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    c = Controller()
    log("pearl-fan started")
    try:
        while RUN["go"]:
            t0 = time.monotonic()
            try:
                interval = c.cycle()
            except Exception as e:
                log(f"cycle error: {e}; fail-safe fans 100%")
                try:
                    c.failsafe(f"fan service error: {e}")
                except Exception:
                    pass
                interval = 3.0
            while RUN["go"] and time.monotonic() - t0 < interval:
                time.sleep(0.25)
    finally:
        # service stopping: fail safe
        try:
            c.failsafe("fan service stopped")
            log("pearl-fan stopped; fans set to 100% (fail-safe)")
        except Exception:
            pass


if __name__ == "__main__":
    main()
