"""GPU temperature and fan watchdog. Hard limits are read only from pearl.conf."""
import copy
import csv
import io
import math
import os
import threading
import time

import pearl_gpu as gpu
from pearl_common import load_conf, load_json, log_event, save_json, state_dir

POLL_SECONDS = 5
STEP_SECONDS = 10
COOL_SECONDS = 300
WINDOW_SECONDS = 3600
MAX_TRIPS = 3

DEFAULTS = {
    "HARD_MAX_TEMP": "85",
    "HARD_MAX_MEM_TEMP": "105",
    "HARD_MIN_FAN": "30",
    "SAFETY_FAN_HOT_TEMP": "65",
}

FORBIDDEN = {k.lower() for k in (
    *DEFAULTS.keys(), "HARD_MAX_POWER", "hard_limits", "hardLimits",
    "max_temp", "max_mem_temp", "min_fan", "safety_fan_hot_temp",
)}


def number(v):
    try:
        x = float(str(v).replace("%", "").strip())
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def limits():
    c = load_conf()
    out = {}
    for key, default in DEFAULTS.items():
        v = number(c.get(key, default))
        if v is None or v < 0 or (key != "HARD_MIN_FAN" and (v < 30 or v > 120)) or (key == "HARD_MIN_FAN" and v > 100):
            v = float(default)
        out[key] = v
    return {
        "max_temp": out["HARD_MAX_TEMP"],
        "max_mem_temp": out["HARD_MAX_MEM_TEMP"],
        "min_fan": out["HARD_MIN_FAN"],
        "fan_hot_temp": out["SAFETY_FAN_HOT_TEMP"],
        "source": "pearl.conf",
    }


def contains_limits(value):
    if isinstance(value, dict):
        for k, v in value.items():
            name = str(k).strip()
            if name.lower().startswith("hard_") or name.lower() in FORBIDDEN or name.upper().startswith("SAFETY_"):
                return True
            if contains_limits(v):
                return True
    elif isinstance(value, list):
        return any(contains_limits(v) for v in value)
    elif isinstance(value, str):
        upper = value.upper()
        if any(k in upper for k in (*DEFAULTS.keys(), "HARD_MAX_POWER")):
            return True
    return False


def ensure_config():
    from pearl_common import conf_path
    p = conf_path()
    try:
        with open(p, "r+b") as f:
            raw = f.read()
            existing = set()
            for line in raw.decode("utf-8-sig", errors="replace").splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    existing.add(line.split("=", 1)[0].strip().upper())
            missing = [(k, v) for k, v in DEFAULTS.items() if k not in existing]
            if missing:
                nl = b"\r\n" if b"\r\n" in raw else b"\n"
                f.seek(0, os.SEEK_END)
                if raw and not raw.endswith((b"\n", b"\r")):
                    f.write(nl)
                f.write(nl.join(f"{k}={v}".encode("ascii") for k, v in missing) + nl)
    except FileNotFoundError:
        pass


def nvml_fans(index):
    """Read each fan without changing fan settings."""
    if os.name != "nt":
        return []
    try:
        import ctypes as c
        n = c.WinDLL("nvml.dll")
        n.nvmlDeviceGetHandleByIndex_v2.argtypes = [c.c_uint, c.POINTER(c.c_void_p)]
        if n.nvmlInit_v2():
            return []
        try:
            h = c.c_void_p()
            if n.nvmlDeviceGetHandleByIndex_v2(int(index), c.byref(h)):
                return []
            count = c.c_uint()
            if n.nvmlDeviceGetNumFans(h, c.byref(count)):
                return []
            values = []
            for i in range(min(count.value, 8)):
                v = c.c_uint()
                if n.nvmlDeviceGetFanSpeed_v2(h, c.c_uint(i), c.byref(v)) == 0:
                    values.append(float(v.value))
            return values
        finally:
            n.nvmlShutdown()
    except Exception:
        return []


def read_sensors():
    fields = "index,temperature.gpu,temperature.memory,fan.speed,power.limit"
    rc, out, err = gpu._run_smi(["--query-gpu=" + fields, "--format=csv,noheader,nounits"], timeout=5)
    memory_field = True
    if rc != 0:
        memory_field = False
        fields = "index,temperature.gpu,fan.speed,power.limit"
        rc, out, err = gpu._run_smi(["--query-gpu=" + fields, "--format=csv,noheader,nounits"], timeout=5)
    if rc != 0:
        raise RuntimeError((err or out or "nvidia-smi failed").strip()[:200])
    result = []
    for row in csv.reader(io.StringIO(out)):
        if not row or not any(x.strip() for x in row):
            continue
        p = [x.strip() for x in row]
        if memory_field and len(p) >= 5:
            idx, core, mem, fan, pl = p[:5]
        elif not memory_field and len(p) >= 4:
            idx, core, fan, pl = p[:4]
            mem = None
        else:
            raise RuntimeError("unexpected nvidia-smi sensor output")
        if not idx.isdigit():
            raise RuntimeError("unexpected nvidia-smi GPU index")
        fans = nvml_fans(idx)
        f = number(fan)
        if f is not None:
            fans.append(f)
        result.append({
            "index": int(idx),
            "core": number(core),
            "memory": number(mem),
            "fan": min(fans) if fans else None,
            "power_limit": number(pl),
        })
    if not result:
        raise RuntimeError("nvidia-smi returned no GPUs")
    mem_available = any(g["memory"] is not None for g in result)
    return result, mem_available


def evaluate(readings, lim):
    hot = []
    cool = True
    low_fan = []
    for g in readings:
        i, core, mem, fan = g["index"], g["core"], g["memory"], g["fan"]
        if core is None:
            cool = False
        elif core >= lim["max_temp"]:
            hot.append(f"GPU{i} core {core:.1f}C (limit {lim['max_temp']:g}C)")
        if mem is not None and mem >= lim["max_mem_temp"]:
            hot.append(f"GPU{i} memory {mem:.1f}C (limit {lim['max_mem_temp']:g}C)")
        warm = (core is not None and core >= lim["fan_hot_temp"]) or (
            mem is not None and mem >= lim["max_mem_temp"] - 20)
        if fan is not None and fan <= 0 and warm:
            hot.append(f"GPU{i} fan 0% at {core:.1f}C" if core is not None else f"GPU{i} fan 0% while hot")
        if fan is not None and 0 < fan < lim["min_fan"] and warm:
            low_fan.append(f"GPU{i} fan {fan:g}% is below {lim['min_fan']:g}%")
        if core is not None and core > lim["max_temp"] - 10:
            cool = False
        if mem is not None and mem > lim["max_mem_temp"] - 10:
            cool = False
        if fan is not None and fan <= 0 and warm:
            cool = False
    return hot, cool, low_fan


def detect_fan_software():
    known = (
        ("armoury", "ASUS Armoury Crate"),
        ("asusfancontrol", "ASUS Fan Control"),
        ("msiafterburner", "MSI Afterburner"),
        ("gputweak", "ASUS GPU Tweak"),
        ("fancontrol", "FanControl"),
    )
    found = []
    for p in gpu.query_os_processes():
        name = str(p.get("name", "")).lower()
        for prefix, label in known:
            if name.startswith(prefix) and label not in found:
                found.append(label)
    return found


class SafetyWatchdog:
    def __init__(self, agent, reader=None, clock=None):
        self.a = agent
        self.reader = reader or read_sensors
        self.clock = clock or time.time
        self.path = os.path.join(state_dir(), "safety.json")
        saved = load_json(self.path, {})
        if not isinstance(saved, dict):
            saved = {}
        self.state = {
            "phase": saved.get("phase", "normal"),
            "cap": saved.get("cap"),
            "reason": saved.get("reason", ""),
            "changed_at": saved.get("changed_at", 0),
            "trips": saved.get("trips", []) if isinstance(saved.get("trips"), list) else [],
            "last_event": saved.get("last_event"),
            "event_id": saved.get("event_id", ""),
        }
        if self.state["phase"] not in ("normal", "400", "350", "stopped", "locked"):
            self.state["phase"] = "stopped"
            self.state["cap"] = 350
            self.state["reason"] = "restored unknown safety state"
        self.cool_since = None
        self.readings = []
        self.sensor_errors = 0
        self.last_poll = None
        self.error = ""
        self.low_fan = []
        self.fan_software = []
        self.last_software_check = 0
        self.lim = limits()

    def save(self):
        try:
            save_json(self.path, self.state)
        except OSError as e:
            log_event("safety-err", f"could not save safety state: {e}")

    def blocked(self):
        return self.state["phase"] in ("stopped", "locked")

    def message(self):
        s = self.state
        if s["phase"] == "locked":
            return f"GPU safety stop: {s['reason']}; repeated trips, manual restart required"
        if s["phase"] == "stopped":
            return f"GPU safety stop: {s['reason']}; waiting for 5 continuous minutes of cooling"
        if s["phase"] in ("400", "350"):
            return f"GPU safety: {s['reason']}; power limited to {s['cap']} W"
        return ""

    def recent(self, now):
        self.state["trips"] = [t for t in self.state["trips"]
                               if isinstance(t, (int, float)) and now - t < WINDOW_SECONDS]
        return len(self.state["trips"])

    def event(self, message):
        self.state["event_id"] = f"{time.time_ns()}"
        self.state["last_event"] = {"id": self.state["event_id"], "at": self.clock(), "message": message}
        log_event("safety", message)

    def set_power(self, cap):
        ok = True
        indices = [g["index"] for g in self.readings] or [0]
        for i in indices:
            current = next((g["power_limit"] for g in self.readings if g["index"] == i), None)
            target = int(min(cap, current)) if current and current > 0 else int(cap)
            rc, out, err = gpu._run_smi(["-i", str(i), "-pl", str(target)], timeout=5)
            if rc:
                ok = False
                log_event("safety-err", f"GPU{i}: could not set power limit to {target} W: {(err or out or '').strip()[:160]}")
        return ok

    def stop_mining(self, now, reason, locked=False):
        self.state.update(phase="locked" if locked else "stopped", cap=350,
                          reason=reason, changed_at=now)
        self.cool_since = None
        try:
            # Reset mining clocks before AI or any other workload can use the GPU.
            self.a.miner.stop(reset_gpu_clocks=not self.ai_active())
        except Exception as e:
            log_event("safety-err", f"error stopping miner for safety: {e}")
        self.event(self.message())
        self.save()

    def ai_active(self):
        a = self.a
        return a.rt.get("handoff_mode") == "ai" or bool(
            a.miner.paused and ("AI" in str(a.miner.pause_reason) or "Strata" in str(a.miner.pause_reason)))

    def mining(self):
        m = self.a.miner
        return bool(m.is_running())

    def sample(self):
        try:
            readings, _ = self.reader()
            return readings, ""
        except Exception as e:
            return [], str(e)[:200] or "sensor read failed"

    def tick(self):
        now = self.clock()
        self.lim = limits()
        readings, error = self.sample()
        if now - self.last_software_check >= 300:
            self.last_software_check = now
            try:
                current = detect_fan_software()
                if current != self.fan_software:
                    log_event("safety", "checking for other fan-control software; detected: " + (", ".join(current) or "no fan-control software"))
                self.fan_software = current
            except Exception:
                pass

        a = self.a
        with a.miner.lock:
            with gpu.gpu_control_lock:
                now = self.clock()
                self.last_poll = now
                self.readings = readings
                hot, cool, low = evaluate(readings, self.lim)
                missing = bool(error) or any(g["core"] is None for g in readings)
                if missing:
                    self.sensor_errors += 1
                    self.error = error or "core temperature unreadable"
                    cool = False
                    if self.sensor_errors >= 3:
                        hot.append("GPU temperature sensor unavailable: " + self.error)
                else:
                    self.sensor_errors = 0
                    self.error = ""
                if low and low != self.low_fan:
                    log_event("safety", "; ".join(low) + "; fan control remains with the GPU/vendor software")
                self.low_fan = low
                count = self.recent(now)
                phase = self.state["phase"]
                active_mining = self.mining() and not self.ai_active()

                if phase in ("stopped", "locked") and self.mining():
                    try:
                        a.miner.stop(reset_gpu_clocks=True)
                    except Exception as e:
                        log_event("safety-err", f"retrying safety stop failed: {e}")

                if phase == "normal":
                    if hot and active_mining:
                        self.state["trips"].append(now)
                        count += 1
                        self.cool_since = None
                        reason = "; ".join(hot)
                        if count > MAX_TRIPS:
                            self.stop_mining(now, reason, locked=True)
                            return
                        current = [g["power_limit"] for g in readings if g["power_limit"]]
                        highest = max(current) if current else 450
                        if highest > 400:
                            target, next_phase = 400, "400"
                        elif highest > 350:
                            target, next_phase = 350, "350"
                        else:
                            target, next_phase = 350, "stopped"
                        if next_phase == "stopped":
                            self.stop_mining(now, reason, locked=count >= MAX_TRIPS)
                            return
                        self.state.update(phase=next_phase, cap=target, reason=reason, changed_at=now)
                        ok = self.set_power(target)
                        self.event(self.message())
                        self.save()
                        if not ok:
                            self.escalate(now, reason, count)
                    return

                if phase in ("400", "350"):
                    if hot and active_mining:
                        self.cool_since = None
                        self.state["reason"] = "; ".join(hot)
                        if now - self.state["changed_at"] >= STEP_SECONDS:
                            self.escalate(now, self.state["reason"], count)
                        return
                    # Keep enforcing the reduced limit if another program changes it.
                    if active_mining and any(g["power_limit"] and g["power_limit"] > self.state["cap"]
                                             for g in readings):
                        gpu._run_smi(["-i", str(readings[0]["index"]), "-pl", str(self.state["cap"])], timeout=5)
                        for g in readings[1:]:
                            if g["power_limit"] and g["power_limit"] > self.state["cap"]:
                                gpu._run_smi(["-i", str(g["index"]), "-pl", str(self.state["cap"])], timeout=5)

                if phase == "locked":
                    return

                if hot and phase == "stopped":
                    self.state["reason"] = "; ".join(hot)

                if not cool or hot:
                    self.cool_since = None
                    return
                if self.cool_since is None:
                    self.cool_since = now
                    return
                if now - self.cool_since >= COOL_SECONDS:
                    self.recover(manual=False)

    def escalate(self, now, reason, count):
        phase = self.state["phase"]
        if phase == "400":
            self.state.update(phase="350", cap=350, reason=reason, changed_at=now)
            self.cool_since = None
            ok = self.set_power(350)
            self.event(self.message())
            self.save()
            if ok:
                return
            reason += "; could not apply reduced power limit"
        self.stop_mining(now, reason, locked=count >= MAX_TRIPS)

    def recover(self, manual=False):
        a = self.a
        previous = self.state["phase"]
        self.state.update(phase="normal", cap=None, reason="", changed_at=self.clock())
        self.cool_since = None
        if manual:
            self.state["trips"] = []
        self.save()

        if a.rt.get("handoff_mode") == "ai" or a.miner.paused or a.handoff_transition:
            # Restore only the power limit. Never restore mining clocks while AI owns the GPU.
            self.restore_power_only()
        elif previous in ("400", "350"):
            self.restore_power_only()
        elif a.run_miner and a.miner.desired_running and not a.miner.ai_hold_check():
            if not a.miner.is_running():
                try:
                    a.miner.reset_backoff()
                    ok, msg = a.miner.start()
                    if not ok:
                        log_event("safety-err", f"safety recovery could not start miner: {msg}")
                except Exception as e:
                    log_event("safety-err", f"safety recovery could not start miner: {e}")
        self.event("GPU safety cleared by manual restart" if manual else
                   "GPU cooled for 5 continuous minutes; restored saved mining settings")
        self.save()

    def restore_power_only(self):
        a = self.a
        readings = self.readings
        devices = gpu.query_gpus()
        conf = a.conf()
        eff = gpu._effective_oc(conf, devices, a.rt.get("oc"))
        indices = [g["index"] for g in readings] or [0]
        for pos, i in enumerate(indices):
            value = gpu._nth(eff.get("power_limit"), pos)
            cap = gpu._nth(str(conf.get("HARD_MAX_POWER") or ""), pos)
            n = number(value)
            c = number(cap)
            if n is None or n <= 0:
                continue
            if c and c > 0:
                n = min(n, c)
            rc, out, err = gpu._run_smi(["-i", str(i), "-pl", str(int(round(n)))], timeout=5)
            if rc:
                log_event("safety-err", f"GPU{i}: could not restore power limit: {(err or out or '').strip()[:160]}")

    def manual_reset(self):
        """Called only by an explicit miner start/restart command."""
        if self.state["phase"] == "normal":
            return 200, ""
        a = self.a
        readings, error = self.sample()
        self.lim = limits()
        hot, _, _ = evaluate(readings, self.lim)
        if error or any(g["core"] is None for g in readings) or hot:
            reason = "; ".join(hot) or error or "core temperature unreadable"
            return 409, f"GPU is still unsafe: {reason}"
        with a.miner.lock:
            with gpu.gpu_control_lock:
                self.readings = readings
                self.recover(manual=True)
        return 200, ""

    def before_start(self):
        """Refuse to start mining into an existing thermal or fan fault."""
        if self.blocked():
            return False, self.message()
        readings, error = self.sample()
        self.lim = limits()
        self.readings = readings or self.readings
        now = self.clock()
        hot, _, _ = evaluate(readings, self.lim)
        if error or any(g["core"] is None for g in readings):
            # Three consecutive failures are required before a sensor-related stop.
            return True, ""
        if hot:
            self.recent(now)
            self.state["trips"].append(now)
            count = len(self.state["trips"])
            self.stop_mining(now, "; ".join(hot), locked=count >= MAX_TRIPS)
            return False, self.message()
        return True, ""

    def status(self):
        now = self.clock()
        s = self.state
        remaining = None
        if s["phase"] not in ("normal", "locked"):
            remaining = COOL_SECONDS if self.cool_since is None else max(0, int(COOL_SECONDS - (now - self.cool_since)))
        lim = self.lim
        return {
            "hard_limits": {
                "max_temp": lim["max_temp"],
                "max_mem_temp": lim["max_mem_temp"],
                "min_fan": lim["min_fan"],
                "fan_hot_temp": lim["fan_hot_temp"],
                "source": "pearl.conf",
                "max_power": [number(x) for x in str(load_conf().get("HARD_MAX_POWER") or "").split(",") if number(x)],
            },
            "watchdog": {
                "enabled": True,
                "poll_seconds": POLL_SECONDS,
                "phase": s["phase"],
                "active": s["phase"] != "normal",
                "stopped": self.blocked(),
                "locked": s["phase"] == "locked",
                "power_cap": s["cap"],
                "reason": s["reason"],
                "message": self.message(),
                "trips_last_hour": len([t for t in s["trips"] if now - t < WINDOW_SECONDS]),
                "max_trips_per_hour": MAX_TRIPS,
                "cooldown_remaining_s": remaining,
                "last_poll": self.last_poll,
                "sensor_error": self.error or None,
                "memory_temperature_available": any(g["memory"] is not None for g in self.readings),
                "readings": copy.deepcopy(self.readings),
                "fan_control": ("PearlOS smart fan control (NVAPI)" if getattr(self.a, "fan", None) and self.a.fan.controlled else "GPU automatic curve / vendor software"),
                "fan_software": list(self.fan_software),
                "warnings": list(self.low_fan),
                "last_event": copy.deepcopy(s["last_event"]),
            },
        }

    def run(self):
        stop = self.a.stop_event
        while not stop.is_set():
            began = time.monotonic()
            try:
                self.tick()
            except Exception as e:
                log_event("safety-err", f"watchdog error: {e}")
                # If the watchdog itself fails during an incident, avoid leaving mining unchecked.
                self.sensor_errors += 1
                if self.sensor_errors >= 3 and self.mining():
                    try:
                        with self.a.miner.lock:
                            self.stop_mining(self.clock(), f"watchdog error: {e}")
                    except Exception as inner:
                        log_event("safety-err", f"could not stop miner: {inner}")
            stop.wait(max(0.5, POLL_SECONDS - (time.monotonic() - began)))
