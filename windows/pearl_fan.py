
"""Windows GPU fan control through the NVIDIA NVAPI client fan interface."""
import contextlib
import copy
import csv
import ctypes as c
import io
import math
import os
import subprocess
import sys
import threading
import time
import uuid

from pearl_common import conf_path, load_conf, load_json, log_event, save_json, state_dir

U = c.c_uint32
DEFAULT_CURVE = [[40, 50], [55, 65], [65, 80], [70, 90], [75, 100]]
INTERVAL = 3
HEARTBEAT_TIMEOUT = 45


class ControlItem(c.Structure):
    _fields_ = [("id", U), ("level", U), ("mode", U), ("reserved", U * 8)]


class Control(c.Structure):
    _fields_ = [("version", U), ("reserved", U), ("count", U),
                ("reserved2", U * 8), ("items", ControlItem * 32)]


class StatusItem(c.Structure):
    _fields_ = [("id", U), ("rpm", U), ("min", U), ("max", U), ("level", U), ("reserved", U * 8)]


class Status(c.Structure):
    _fields_ = [("version", U), ("count", U), ("reserved", c.c_uint64 * 4),
                ("items", StatusItem * 32)]


class NvApi:
    def __init__(self):
        self.lib = c.CDLL("nvapi64.dll")
        q = self.lib.nvapi_QueryInterface
        q.argtypes = [U]
        q.restype = c.c_void_p

        def fn(i, *args):
            p = q(i)
            if not p:
                raise RuntimeError(f"NVAPI interface {i:#x} unavailable")
            return c.CFUNCTYPE(c.c_int, *args)(p)

        self.check(fn(0x0150E828)(), "initialize")
        enum = fn(0xE5AC921F, c.POINTER(c.c_void_p), c.POINTER(c.c_int))
        handles = (c.c_void_p * 64)()
        count = c.c_int()
        self.check(enum(handles, c.byref(count)), "enumerate GPUs")
        bus = fn(0x1BE0B8E5, c.c_void_p, c.POINTER(U))
        ordered = []
        for i in range(count.value):
            b = U()
            self.check(bus(handles[i], c.byref(b)), "read GPU bus")
            ordered.append((b.value, i, handles[i]))
        self.handles = [h for _, _, h in sorted(ordered)]
        self.get_control = fn(0x814B209F, c.c_void_p, c.POINTER(Control))
        self.set_control = fn(0xA58971A5, c.c_void_p, c.POINTER(Control))
        self.get_status = fn(0x35AED5E8, c.c_void_p, c.POINTER(Status))

    @staticmethod
    def check(rc, what):
        if rc:
            raise RuntimeError(f"NVAPI {what} failed ({rc})")

    def control(self, i):
        v = Control()
        v.version = c.sizeof(Control) | (1 << 16)
        self.check(self.get_control(self.handles[i], c.byref(v)), "read fan control")
        if not 0 < v.count <= 32:
            raise RuntimeError(f"NVAPI reported {v.count} fans")
        return v

    def read(self, i):
        v = self.control(i)
        s = Status()
        s.version = c.sizeof(Status) | (1 << 16)
        rc = self.get_status(self.handles[i], c.byref(s))
        status = {}
        if rc == 0:
            for n in range(min(s.count, 32)):
                x = s.items[n]
                status[x.id] = {"rpm": x.rpm, "actual": x.level, "min": x.min, "max": x.max}
        return [dict(id=v.items[n].id, level=v.items[n].level, mode=v.items[n].mode,
                     **status.get(v.items[n].id, {})) for n in range(v.count)]

    def set(self, i, percent):
        v = self.control(i)
        for n in range(v.count):
            x = v.items[n]
            x.mode = 0 if percent is None else 1
            x.level = 0 if percent is None else int(percent)
        self.check(self.set_control(self.handles[i], c.byref(v)), "set fan control")


def number(v, default=None):
    try:
        x = float(v)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def bounded(v, lo, hi, name):
    x = number(v)
    if isinstance(v, bool) or x is None or not lo <= x <= hi:
        raise ValueError(f"{name} must be {lo}-{hi}")
    return int(round(x))


def parse_curve(value):
    if isinstance(value, str):
        pts = []
        for item in value.replace(";", ",").split(","):
            if item.strip():
                pair = item.split(":")
                if len(pair) != 2:
                    raise ValueError("curve points must be temp:fan")
                pts.append(pair)
        value = pts
    if not isinstance(value, (list, tuple)) or not 2 <= len(value) <= 10:
        raise ValueError("curve needs 2-10 points")
    out = []
    for p in value:
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise ValueError("curve points must be [temperature, fan]")
        out.append([bounded(p[0], 0, 120, "curve temperature"), bounded(p[1], 0, 100, "curve fan")])
    for a, b in zip(out, out[1:]):
        if b[0] <= a[0]:
            raise ValueError("curve temperatures must increase")
    return out


def interpolate(curve, temp):
    if temp <= curve[0][0]:
        return float(curve[0][1])
    for (t0, f0), (t1, f1) in zip(curve, curve[1:]):
        if temp <= t1:
            return f0 + (f1 - f0) * (temp - t0) / (t1 - t0)
    return float(curve[-1][1])


CONF_NAMES = {"mode": "FAN_MODE", "curve": "FAN_CURVE", "min": "FAN_MIN",
              "crit": "FAN_CRIT_TEMP", "manual": "FAN"}


def normalize(body):
    if not isinstance(body, dict):
        raise ValueError("fan settings must be an object")
    out = {}
    if "mode" in body and body["mode"] is not None:
        mode = str(body["mode"]).strip().lower()
        if mode not in ("auto", "manual", "default"):
            raise ValueError("mode must be auto, manual or default")
        out["mode"] = mode
    if body.get("curve") is not None:
        out["curve"] = parse_curve(body["curve"])
    if body.get("min") is not None:
        out["min"] = bounded(body["min"], 0, 100, "min")
    if body.get("crit") is not None:
        out["crit"] = bounded(body["crit"], 50, 100, "crit")
    if body.get("manual") is not None:
        vals = body["manual"]
        if isinstance(vals, str):
            vals = [v.strip() for v in vals.split(",")]
        elif not isinstance(vals, list):
            vals = [vals]
        if not vals or len(vals) > 32:
            raise ValueError("manual fan needs 1-32 values")
        out["manual"] = [bounded(v, 0, 100, "manual fan") for v in vals]
    return out


def write_conf(settings):
    p = conf_path()
    values = {}
    for k, name in CONF_NAMES.items():
        if k not in settings:
            continue
        v = settings[k]
        if k == "curve":
            v = ",".join(f"{t}:{f}" for t, f in v)
        elif k == "manual":
            v = ",".join(str(x) for x in v)
        values[name] = str(v)
    try:
        with open(p, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return
    bom = b"\xef\xbb\xbf"
    prefix = bom if raw.startswith(bom) else b""
    text = raw[len(prefix):].decode("utf-8", errors="surrogateescape")
    nl = "\r\n" if "\r\n" in text else "\n"
    out, seen = [], set()
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        key = body.split("=", 1)[0].strip() if "=" in body and not body.lstrip().startswith("#") else ""
        if key in values:
            seen.add(key)
            out.append(f"{key}={values[key]}{line[len(body):] or nl}")
        else:
            out.append(line)
    result = "".join(out)
    for key, value in values.items():
        if key not in seen:
            if result and not result.endswith(("\n", "\r")):
                result += nl
            result += f"{key}={value}{nl}"
    new = prefix + result.encode("utf-8", errors="surrogateescape")
    if new != raw:
        with open(p, "r+b") as f:
            f.seek(0)
            f.write(new)
            f.truncate()


_file_lock = threading.RLock()


@contextlib.contextmanager
def hardware_lock():
    """Serialize fan writes between the agent and its crash guardian."""
    with _file_lock:
        p = os.path.join(state_dir(), "fan-control.lock")
        with open(p, "a+b") as f:
            f.seek(0, os.SEEK_END)
            if f.tell() == 0:
                f.write(b"0")
                f.flush()
            deadline = time.monotonic() + 5
            while True:
                try:
                    f.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("timed out waiting for fan control lock")
                    time.sleep(0.05)
            try:
                yield
            finally:
                f.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def owner_path():
    return os.path.join(state_dir(), "fan-owner.json")


def restore_owned(api, owner=None):
    """Restore only fans recorded as controlled by PearlOS. Caller holds hardware_lock."""
    saved = load_json(owner_path(), {})
    if not isinstance(saved, dict) or not saved.get("gpus"):
        return False
    if owner is not None and saved.get("owner") != owner:
        return False
    remaining = []
    error = None
    for i in saved["gpus"]:
        try:
            api.set(int(i), None)
        except Exception as e:
            remaining.append(i)
            error = e
    if remaining:
        saved["gpus"] = remaining
        save_json(owner_path(), saved)
        raise RuntimeError(f"could not restore stock fan control: {error}")
    try:
        os.remove(owner_path())
    except FileNotFoundError:
        pass
    return True


class Guardian:
    """Independent process that restores driver control if the agent exits or hangs."""
    def __init__(self, owner):
        self.owner = owner
        self.proc = None
        self.last_beat = 0

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def ensure(self):
        if self.alive():
            self.beat()
            return
        script = os.path.abspath(__file__)
        kwargs = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                      cwd=os.path.dirname(script), bufsize=0)
        exe = sys.executable
        args = [exe, script, "--guardian", self.owner]
        if os.name == "nt":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            try:
                self.proc = subprocess.Popen(args, creationflags=flags | 0x01000000, **kwargs)
            except OSError:
                self.proc = subprocess.Popen(args, creationflags=flags, **kwargs)
        else:
            self.proc = subprocess.Popen(args, start_new_session=True, **kwargs)
        ready = []
        proc = self.proc

        def wait_ready():
            try:
                ready.append(proc.stdout.readline())
            except Exception:
                ready.append(b"")

        t = threading.Thread(target=wait_ready, daemon=True)
        t.start()
        t.join(8)
        if not ready or ready[0].strip() != b"ready":
            self.close()
            raise RuntimeError("fan crash guardian did not start")
        self.last_beat = time.monotonic()

    def beat(self):
        if not self.alive():
            raise RuntimeError("fan crash guardian stopped")
        try:
            self.proc.stdin.write(b"beat\n")
            self.proc.stdin.flush()
            self.last_beat = time.monotonic()
        except OSError as e:
            raise RuntimeError(f"fan crash guardian unavailable: {e}")

    def close(self):
        p, self.proc = self.proc, None
        if p is None:
            return
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass
        try:
            p.stdout.close()
        except OSError:
            pass


class FanController:
    def __init__(self, agent, api=None, reader=None, guardian=None):
        self.a = agent
        self.lock = threading.RLock()
        self.api = api
        self.reader = reader or self.read_sensors
        self.owner = uuid.uuid4().hex
        self.guardian = guardian or Guardian(self.owner)
        self.controlled = {}
        self.refs = {}
        self.fans = []
        self.failsafe = False
        self.reason = None
        self.closed = False
        self.conflicts = []
        self.conflict_count = 0
        self.last_conflict = None
        self.last_conflict_log = 0
        self.last_error_log = ("", 0)
        self.wake = threading.Event()
        self.release_reason = "mining is not running"
        self.initialize_settings()

    def initialize_settings(self):
        conf = load_conf()
        base = {"mode": "auto", "curve": copy.deepcopy(DEFAULT_CURVE), "min": 60, "crit": 75, "manual": [80]}
        for k, name in CONF_NAMES.items():
            if conf.get(name):
                try:
                    base.update(normalize({k: conf[name]}))
                except ValueError as e:
                    log_event("fan-err", f"invalid {name} in pearl.conf; using default ({e})")
        with self.a.lock:
            previous = self.a.rt.get("fan") or {}
            if isinstance(previous, dict) and previous.get("version") == 2:
                for k in CONF_NAMES:
                    if k in previous:
                        try:
                            base.update(normalize({k: previous[k]}))
                        except ValueError:
                            pass
            # The old Windows runtime value {"mode": "default"} was only a placeholder.
            self.settings = base
            self.a.rt["fan"] = dict(copy.deepcopy(base), version=2)
        self.a.save_runtime()
        try:
            write_conf(base)
        except OSError as e:
            log_event("fan-err", f"could not save fan settings to pearl.conf: {e}")

        with hardware_lock():
            saved = load_json(owner_path(), {})
            if isinstance(saved, dict) and saved.get("gpus"):
                try:
                    restore_owned(self.get_api())
                    log_event("fan", "restored stock fan control left by previous agent")
                except Exception as e:
                    self.error(e)

    def get_api(self):
        if self.api is None:
            self.api = NvApi()
        return self.api

    def error(self, e):
        msg = str(e)
        now = time.monotonic()
        if msg != self.last_error_log[0] or now - self.last_error_log[1] >= 60:
            log_event("fan-err", msg)
            self.last_error_log = (msg, now)

    def effective(self):
        s = copy.deepcopy(self.settings)
        from pearl_safety import limits
        lim = limits()
        hard_min = max(0, int(round(lim["min_fan"])))
        s["min"] = max(int(s["min"]), hard_min)
        s["crit"] = min(int(s["crit"]), int(round(lim["max_temp"])))
        s["mem_crit"] = min(100, int(round(lim["max_mem_temp"])))
        return s

    def read_sensors(self):
        safety = getattr(self.a, "safety", None)
        if safety is not None and safety.last_poll and time.time() - safety.last_poll <= 12:
            if safety.readings and not safety.error:
                return copy.deepcopy(safety.readings)
        import pearl_gpu
        rc, out, err = pearl_gpu._run_smi(
            ["--query-gpu=index,temperature.gpu,temperature.memory", "--format=csv,noheader,nounits"], timeout=5)
        if rc:
            rc, out, err = pearl_gpu._run_smi(
                ["--query-gpu=index,temperature.gpu", "--format=csv,noheader,nounits"], timeout=5)
        if rc:
            raise RuntimeError((err or out or "nvidia-smi failed").strip()[:200])
        result = []
        for row in csv.reader(io.StringIO(out)):
            if len(row) >= 2:
                result.append({"index": int(row[0]), "core": number(row[1]),
                               "memory": number(row[2]) if len(row) > 2 else None})
        return result

    def eligible(self):
        a = self.a
        return (not self.closed and not a.stop_event.is_set()
                and a.rt.get("handoff_mode") != "ai" and not a.miner.paused
                and a.miner.is_running()
                and not (getattr(a, "safety", None) and a.safety.blocked()))

    def configure(self, body):
        changes = normalize(body)
        if not changes:
            return 400, {"ok": False, "error": "nothing to change"}
        with self.lock:
            new = copy.deepcopy(self.settings)
            if changes.get("mode") == "manual" and "manual" not in changes and self.settings.get("mode") != "manual":
                targets = [self.controlled[i] for i in sorted(self.controlled)]
                new["manual"] = targets or list(self.settings.get("manual") or [80])
            new.update(changes)
            if new != self.settings:
                self.settings = new
                self.refs.clear()
                with self.a.lock:
                    self.a.rt["fan"] = dict(copy.deepcopy(new), version=2)
                    self.a.save_runtime()
                try:
                    write_conf(new)
                except OSError as e:
                    self.error(e)
                log_event("fan", f"fan settings saved: mode={new['mode']}, curve={new['curve']}, min={new['min']}%, critical={new['crit']}C")
                # Apply releases immediately, including switching to driver control.
                if new["mode"] == "default":
                    try:
                        self.release("driver fan control selected")
                    except Exception as e:
                        self.error(e)
            self.wake.set()
            return 200, {"ok": True, "fan_mode": new["mode"], "fan_curve": new["curve"],
                         "fan_min": new["min"], "fan_crit_temp": new["crit"],
                         "message": "Windows fan settings saved; applying through NVIDIA NVAPI"}

    def release(self, reason="mining stopped", force=False):
        with self.lock:
            with hardware_lock():
                owned = load_json(owner_path(), {})
                changed = False
                if isinstance(owned, dict) and owned.get("owner") == self.owner:
                    changed = restore_owned(self.get_api(), self.owner)
                if changed:
                    log_event("fan", f"fans returned to NVIDIA stock automatic control: {reason}")
                self.controlled.clear()
                self.refs.clear()
                self.release_reason = reason
                for f in self.fans:
                    f["target"] = None

    def vendor_names(self):
        safety = getattr(self.a, "safety", None)
        return list(getattr(safety, "fan_software", []) or [])

    def tick(self):
        # Serialize with miner stop so a tick cannot retake fans after an AI handoff.
        with self.a.miner.lock:
            with self.lock:
                if self.closed:
                    return
                try:
                    if self.guardian.alive():
                        self.guardian.beat()
                except Exception as e:
                    self.error(e)
                try:
                    sensors = self.reader()
                except Exception:
                    sensors = []
                try:
                    self._tick(sensors)
                except Exception as e:
                    self.error(e)
                    self.failsafe = True
                    self.reason = str(e)
                    try:
                        self.release("fan control error")
                    except Exception as inner:
                        self.error(inner)

    def _tick(self, sensors):
        api = self.get_api()
        s = self.effective()
        safety = getattr(self.a, "safety", None)
        safety_active = bool(safety and safety.state.get("phase") in ("400", "350"))
        eligible = self.eligible()
        use_driver = s["mode"] == "default" and not safety_active
        if not eligible or use_driver:
            reason = ("driver fan control selected" if eligible else
                      "AI mode" if self.a.rt.get("handoff_mode") == "ai" or self.a.miner.paused else
                      "mining stopped")
            if self.controlled or (load_json(owner_path(), {}) or {}).get("owner") == self.owner:
                self.release(reason)
        by_index = {int(g["index"]): g for g in sensors}
        rows = []
        failsafe = False
        reasons = []
        for i in range(len(api.handles) if hasattr(api, "handles") else api.count):
            sensor = by_index.get(i)
            if sensor is None and len(sensors) == 1 and len(api.handles if hasattr(api, "handles") else [0]) == 1:
                sensor = sensors[0]
            sensor = sensor or {}
            temp = number(sensor.get("core"))
            mem = number(sensor.get("memory"))
            target = None
            emergency = False
            ok = True
            with hardware_lock():
                current = api.read(i)
                if eligible and not use_driver:
                    if temp is None:
                        target, emergency, failsafe = 100, True, True
                        reasons.append(f"GPU{i}: temperature unreadable")
                    elif safety_active or temp >= s["crit"] or (mem is not None and mem >= s["mem_crit"]):
                        target, emergency = 100, True
                    elif s["mode"] == "manual":
                        vals = s["manual"] or [80]
                        target = vals[i] if len(vals) > 1 and i < len(vals) else vals[0]
                    else:
                        ref = self.refs.get(i)
                        if ref is None or temp >= ref or temp <= ref - 3:
                            ref = temp
                        self.refs[i] = ref
                        target = int(round(interpolate(s["curve"], ref)))
                    minimum = max([int(s["min"])] + [int(f.get("min") or 0) for f in current])
                    target = max(minimum, min(100, int(round(target))))
                    previous = self.controlled.get(i)
                    if previous is not None and target < previous and s["mode"] == "auto":
                        target = max(target, previous - 5)
                    self.guardian.ensure()

                    now = time.time()
                    differs = any(f["mode"] != 1 or int(f["level"]) != int(previous) for f in current) if previous is not None else False
                    if differs:
                        self.conflict_count += 1
                        self.conflicts = [t for t in self.conflicts if now - t < 120] + [now]
                        vendors = ", ".join(self.vendor_names()) or "another program"
                        observed = ", ".join(
                            f"{x['level']}%" if x["mode"] == 1 else "driver auto" for x in current if
                            x["mode"] != 1 or int(x["level"]) != int(previous))
                        self.last_conflict = {
                            "at": now,
                            "message": f"GPU{i} fan control was changed externally to {observed} (PearlOS set {previous}%); running fan software: {vendors}",
                        }
                        if now - self.last_conflict_log >= 60:
                            self.last_conflict_log = now
                            log_event("fan-conflict", self.last_conflict["message"] + "; reapplying PearlOS fan settings")

                    owned = load_json(owner_path(), {})
                    if not isinstance(owned, dict) or owned.get("owner") != self.owner:
                        owned = {"owner": self.owner, "gpus": []}
                    if i not in owned["gpus"]:
                        owned["gpus"].append(i)
                        save_json(owner_path(), owned)
                    if any(f["mode"] != 1 or int(f["level"]) != target for f in current):
                        try:
                            api.set(i, target)
                        except Exception as e:
                            ok = False
                            raise RuntimeError(f"GPU{i}: cannot set fan speed: {e}")
                    if previous is None:
                        log_event("fan", f"GPU{i}: Windows smart fan control active through NVAPI, mode={s['mode']}, target={target}%")
                    self.controlled[i] = target
                    self.release_reason = None
            actual = [f["actual"] for f in current if f.get("actual") is not None]
            rows.append({
                "index": i, "temp": temp, "mem_temp": mem, "target": target,
                "actual": min(actual) if actual else None, "emergency": emergency, "set_ok": ok,
                "details": [{"id": f["id"], "rpm": f.get("rpm"), "actual": f.get("actual")} for f in current],
            })
        self.fans = rows
        self.failsafe = failsafe
        self.reason = "; ".join(reasons) or None

    def status(self):
        with self.lock:
            s = self.effective()
            now = time.time()
            recent = [t for t in self.conflicts if now - t < 120]
            return {
                "fan_mode": s["mode"],
                "fan_curve": s["curve"],
                "fan_min": s["min"],
                "fan_crit_temp": s["crit"],
                "fan_failsafe": self.failsafe,
                "fan_failsafe_reason": self.reason,
                "fan_service": "active" if not self.closed else "inactive",
                "fans": copy.deepcopy(self.fans),
                "fan_control": {
                    "backend": "NVAPI",
                    "active": bool(self.controlled),
                    "released_reason": self.release_reason,
                    "manual": list(s.get("manual") or []),
                    "guardian": self.guardian.alive(),
                    "vendor_software": self.vendor_names(),
                    "conflict": bool(recent),
                    "conflicts_recent": len(recent),
                    "conflicts_total": self.conflict_count,
                    "last_conflict": copy.deepcopy(self.last_conflict),
                },
            }

    def run(self):
        stop = self.a.stop_event
        try:
            while not stop.is_set():
                began = time.monotonic()
                self.wake.clear()
                try:
                    self.tick()
                except Exception as e:
                    self.error(e)
                deadline = began + INTERVAL
                # NVAPI reads are cheap; correct competing changes sooner than the next curve update.
                while not stop.is_set():
                    left = deadline - time.monotonic()
                    if self.wake.wait(max(0.05, min(0.5, left))):
                        break
                    if time.monotonic() >= deadline:
                        break
                    try:
                        if self.external_change():
                            break
                    except Exception as e:
                        self.error(e)
                        break
        finally:
            if stop.is_set():
                self.close()

    def external_change(self):
        """Wake the controller when another program changes an active fan setting."""
        with self.lock:
            if self.closed or not self.controlled or self.api is None:
                return False
            for i, target in list(self.controlled.items()):
                current = self.api.read(i)
                if any(x["mode"] != 1 or int(x["level"]) != int(target) for x in current):
                    return True
            return False

    def close(self):
        with self.lock:
            self.closed = True
            try:
                self.release("agent stopped")
            except Exception as e:
                self.error(e)
            finally:
                # Closing the pipe also makes the guardian retry restoration.
                self.guardian.close()


def guardian_main(owner):
    # Load the driver interface before announcing readiness.
    api = NvApi()
    last = [time.monotonic()]
    ended = threading.Event()

    def listen():
        try:
            stream = sys.stdin.buffer if sys.stdin is not None else None
            if stream is None:
                return
            while True:
                line = stream.readline()
                if not line:
                    break
                last[0] = time.monotonic()
        finally:
            ended.set()

    threading.Thread(target=listen, daemon=True).start()
    sys.stdout.write("ready\n")
    sys.stdout.flush()
    reason = "agent exited"
    while not ended.wait(0.25):
        if time.monotonic() - last[0] > HEARTBEAT_TIMEOUT:
            reason = "fan controller stopped responding"
            break
    for attempt in range(10):
        try:
            with hardware_lock():
                if restore_owned(api, owner):
                    log_event("fan", f"fan guardian restored NVIDIA stock automatic control: {reason}")
            return 0
        except Exception as e:
            log_event("fan-err", f"fan guardian restore failed: {e}")
            time.sleep(1)
    return 1


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    if len(sys.argv) == 3 and sys.argv[1] == "--guardian":
        sys.exit(guardian_main(sys.argv[2]))
    elif len(sys.argv) == 2 and sys.argv[1] == "--restore":
        with hardware_lock():
            restore_owned(NvApi())
    else:
        import json
        n = NvApi()
        print(json.dumps([n.read(i) for i in range(len(n.handles))]))
