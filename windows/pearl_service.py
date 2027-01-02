#!/usr/bin/env python3
"""PearlOS for Windows background service.

Runs at boot as SYSTEM (no sign-in needed):
  - Supervises SRBMiner-Multi with OC & failover pools
  - Auto-pauses mining when Hermes / Strata / local AI uses the GPU
  - Serves the local Vaporwave / Matrix neon web UI & control API on 127.0.0.1:8080
  - Reports stats to the Pearl Rigs dashboard (as rig 3dbrick, os="pearlos-windows")
    and executes queued dashboard commands + shared_config sync
"""
import argparse
import html
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pearl_common import (
    migrate_gpu_sharing_config,
    DEFAULT_DASHBOARD_HOME,
    VERSION,
    lan_ip,
    load_conf,
    load_json,
    log_event,
    recent_events,
    save_json,
    short_wallet,
    state_dir,
)
from pearl_gpu import apply_oc, detect_ai_gpu_usage, query_driver, query_gpus
from pearl_miner import MinerManager, SRBMINER_DEFAULT_VERSION, query_srbminer_api
from pearl_os_switch import reboot_into_pearlos
from pearl_update import run_signed_update
import pearl_handoff

UA = f"pearl-windows/{VERSION}"
ALLOWED_COMMANDS = {
    ("POST", "/api/oc"): 120,
    ("POST", "/api/miner/restart"): 30,
    ("POST", "/api/miner/start"): 30,
    ("POST", "/api/miner/stop"): 20,
    ("POST", "/api/display"): 15,
    ("POST", "/api/fan"): 15,
    ("POST", "/api/update"): 60,
    ("POST", "/api/sheet"): 30,
    ("POST", "/api/miner/version"): 180,
    ("POST", "/api/gpu-sharing"): 20,
    ("POST", "/api/force-mining"): 120,
    ("POST", "/api/os/switch"): 30,
    ("POST", "/api/safety/ack"): 15,
    ("POST", "/api/safety/revert"): 30,
}


def http_json(url, method="GET", body=None, headers=None, timeout=15):
    data = None if body is None else json.dumps(body).encode("utf-8")
    h = {"User-Agent": UA, "Accept": "application/json"}
    if data is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw.decode("utf-8", "replace") or "null")
            except ValueError:
                return r.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw.decode("utf-8", "replace") or "null")
        except Exception:
            return e.code, raw.decode("utf-8", "replace")


class PearlWindowsAgent:
    def __init__(self, run_miner=True):
        self.started_at = time.time()
        self.run_miner = run_miner
        self.lock = threading.RLock()
        self.state_file = os.path.join(state_dir(), "runtime-state.json")
        self.rev_file = os.path.join(state_dir(), "shared-config-rev.json")
        self.rt = load_json(self.state_file, {})
        self.rt.setdefault("display_mode", "neon")
        self.rt.setdefault("gpu_sharing", {"auto_pause": True, "manual_pause": False})
        self.rt.setdefault("oc", {})
        self.rt.setdefault("force_mining", False)
        self.rt.setdefault("fan", {"mode": "default"})
        self.rt.setdefault("sheet", {})
        self.ai_status = {"active": False, "processes": [], "summary": []}
        self.ai_last_seen = 0.0
        self.base_url = None
        self.base_url_at = 0.0
        self.last_dash_err = None
        self.stop_event = threading.Event()
        self.policy_lock = threading.RLock()
        self.miner = MinerManager(self.conf, self.runtime_state)
        self.handoff_transition = False
        self.miner.ai_hold_check = lambda: self.rt.get("handoff_mode") == "ai" or self.handoff_transition
        self.handoff = pearl_handoff.Handoff(self)
        self.safety = None
        self.fan = None
        self._sync_context = threading.local()

    def enable_safety(self):
        import pearl_gpu
        from pearl_safety import SafetyWatchdog, ensure_config
        try:
            ensure_config()
        except OSError as e:
            log_event("safety-err", f"could not add safety defaults to pearl.conf; using default limits: {e}")
        self.safety = SafetyWatchdog(self)
        self.miner.safety = self.safety
        pearl_gpu.safety_controller = self.safety

    def conf(self):
        return load_conf()

    def runtime_state(self):
        with self.lock:
            return dict(self.rt)

    def save_runtime(self):
        with self.lock:
            save_json(self.state_file, self.rt)

    def _apply_gpu_sharing_policy(self):
        with self.policy_lock:
            if getattr(self, "handoff_transition", False):
                return
            if self.rt.get("force_mining"):
                if self.rt.get("handoff_mode") != "mine":
                    self.handoff.set_mode("mine")
                if self.miner.paused:
                    self.ai_last_seen = 0.0
                    self.miner.set_paused(False)
                return
            if self.rt.get("handoff_mode") == "ai":
                self.ai_status = detect_ai_gpu_usage(self.conf(), miner_running=self.miner.is_running())
                self.miner.set_paused(True, pearl_handoff.AI_REASON)
                self.miner.pause_reason = pearl_handoff.AI_REASON
                return
            self._apply_gpu_sharing_policy_inner()

    def _apply_gpu_sharing_policy_inner(self):
        c = self.conf()
        try:
            cooldown = int(c.get("AI_RESUME_COOLDOWN_SECONDS") or 20)
        except ValueError:
            cooldown = 20
        with self.lock:
            gs = self.rt.setdefault("gpu_sharing", {"auto_pause": True, "manual_pause": False})
            auto_pause = gs.get("auto_pause", True)
            manual_pause = bool(gs.get("manual_pause", False))

        if manual_pause:
            self.miner.set_paused(True, "manually paused from dashboard")
            return

        ai = detect_ai_gpu_usage(c, miner_running=self.miner.is_running())
        self.ai_status = ai
        now = time.time()
        if auto_pause and ai["active"]:
            self.ai_last_seen = now
            names = ", ".join(ai["summary"][:3]) or "local AI"
            used = ai.get("non_miner_vram_mb")
            detail = f"; {used / 1024:.1f} GB VRAM excluding miner" if used is not None else ""
            self.miner.set_paused(True, f"AI model loaded: {names}{detail}")
        elif self.miner.paused:
            if not auto_pause or (now - self.ai_last_seen >= cooldown):
                self.miner.set_paused(False)

    def collect_stats(self):
        c = self.conf()
        gpus = query_gpus()
        m = query_srbminer_api() if self.miner.is_running() else None
        algos = []
        per_gpu = {}
        total_hs = 0.0
        accepted = 0
        rejected = 0
        pool_url = c.get("POOL") or "pearl-ca1.luckypool.io:3360"
        if isinstance(m, dict):
            for a in m.get("algorithms") or []:
                hr = a.get("hashrate") or {}
                sh = a.get("shares") or {}
                p = a.get("pool")
                if isinstance(p, dict):
                    p = p.get("pool")
                if p:
                    pool_url = p
                gpu_map = hr.get("gpu") or {}
                for k, v in gpu_map.items():
                    if str(k).startswith("gpu"):
                        try:
                            idx = int(str(k)[3:])
                            per_gpu[str(idx)] = float(v)
                        except Exception:
                            pass
                tot = hr.get("gpu", {}).get("total")
                if tot is None:
                    tot = hr.get("total")
                try:
                    total_hs += float(tot or 0)
                except Exception:
                    pass
                try:
                    accepted += int(sh.get("accepted") or 0)
                    rejected += int(sh.get("rejected") or 0)
                except Exception:
                    pass
                algos.append({
                    "name": a.get("name") or c.get("ALGO") or "pearlhash",
                    "pool": p or pool_url,
                    "now": tot,
                    "1min": tot,
                    "accepted": sh.get("accepted") or 0,
                    "rejected": sh.get("rejected") or 0,
                })

        miner_running = self.miner.is_running()
        miner_api_ok = m is not None
        if self.miner.paused:
            pool_status = "paused"
            pool_connected = False
        elif miner_api_ok and total_hs > 0:
            pool_status = "connected"
            pool_connected = True
        elif miner_running:
            pool_status = "no_hashrate"
            pool_connected = False
        else:
            pool_status = "disconnected"
            pool_connected = False

        with self.lock:
            gs = dict(self.rt.get("gpu_sharing") or {"auto_pause": True, "manual_pause": False})
            disp = self.rt.get("display_mode") or "neon"
            fan = dict(self.rt.get("fan") or {"mode": "default"})
            sheet = dict(self.rt.get("sheet") or {})
            mver = self.rt.get("miner_version") or c.get("SRBMINER_VERSION") or SRBMINER_DEFAULT_VERSION

        gs["active_ai_processes"] = self.ai_status.get("summary") or []
        gs["handoff_mode"] = self.rt.get("handoff_mode") or "auto"
        gs["force_mining"] = bool(self.rt.get("force_mining", False))
        for k in ("total_vram_mb", "miner_vram_mb", "non_miner_vram_mb", "threshold_mb"):
            if k in self.ai_status:
                gs[k] = self.ai_status[k]
        worker = sheet.get("worker") or c.get("WORKER_NAME") or "3DBRICK"

        return {
            "os": "pearlos-windows",
            "rig": worker,
            "rig_name": worker,
            "hostname": socket.gethostname(),
            "algo": sheet.get("algo") or c.get("ALGO") or "pearlhash",
            "pool": pool_url,
            "pool_connected": pool_connected,
            "pool_status": pool_status,
            "miner_service": "active" if miner_running else ("paused" if self.miner.paused or (self.safety and self.safety.blocked()) else "inactive"),
            "miner_api": miner_api_ok,
            "miner_version": f"SRBMiner-Multi {mver}",
            "miner_versions": {"active": mver, "installed": [mver]},
            "total_hashrate": total_hs,
            "hashrate_unit": "H/s",
            "per_gpu_hash": per_gpu,
            "algorithms": algos,
            "accepted": accepted,
            "rejected": rejected,
            "gpus": gpus,
            "driver": query_driver(),
            "uptime_seconds": int(time.time() - self.started_at),
            "wallet": short_wallet(sheet.get("wallet") or c.get("WALLET") or ""),
            "wallet_changed": False,
            "display_mode": disp,
            "fan_mode": fan.get("mode", "default"),
            "fan_curve": fan.get("curve"),
            "fan_min": fan.get("min"),
            "fan_crit_temp": fan.get("crit"),
            "pearlos_version": VERSION,
            "signed_updates": True,
            "force_mining": bool(self.rt.get("force_mining", False)),
            "handoff_mode": self.rt.get("handoff_mode") or "auto",
            "mining_paused": self.miner.paused or bool(self.safety and self.safety.blocked()),
            "pause_reason": (self.safety.message() if self.safety and self.safety.blocked()
                             and self.rt.get("handoff_mode") != "ai"
                             else (self.miner.pause_reason if self.miner.paused else None)),
            "safety": self.safety.status() if self.safety else None,
            "gpu_sharing": gs,
            "dual_boot": {"can_switch_to": "pearlos-linux"},
            "active_sheet": sheet if sheet else None,
            "lan_ip": lan_ip(),
            "events": recent_events(),
            **(self.fan.status() if getattr(self, "fan", None) is not None else {}),
        }

    def handle_command(self, method, path, body):
        body = body if isinstance(body, dict) else {}
        if (method, path) not in ALLOWED_COMMANDS:
            return 400, {"error": f"command not allowed: {method} {path}"}

        from pearl_safety import contains_limits
        safety = getattr(self, "safety", None)
        if contains_limits(body):
            log_event("safety", f"rejected API change to hard safety limits via {path}")
            return 403, {"ok": False, "error": "Safety limits can only be changed in pearl.conf"}

        if safety is not None:
            syncing = getattr(self._sync_context, "active", False)
            manual_resume = (path == "/api/gpu-sharing" and body.get("manual_pause") is False
                             and (self.rt.get("gpu_sharing") or {}).get("manual_pause") and safety.blocked())
            if path in ("/api/miner/start", "/api/miner/restart") or manual_resume:
                if syncing:
                    if safety.blocked():
                        return 409, {"ok": False, "error": safety.message(), "safety": safety.status()}
                elif safety.blocked():
                    with self.policy_lock:
                        code, msg = safety.manual_reset()
                        if code != 200:
                            return code, {"ok": False, "error": msg, "safety": safety.status()}
                        if path == "/api/miner/restart":
                            if not self.miner.paused and self.rt.get("handoff_mode") != "ai":
                                self.miner.desired_running = True
                                if not self.miner.is_running():
                                    ok, start_msg = self.miner.start()
                                    if not ok:
                                        return 500, {"ok": False, "error": start_msg}
                            return 200, {"ok": True, "message": "GPU safety cleared; miner restart requested",
                                         "safety": safety.status()}

        if path == "/api/force-mining":
            enabled = body.get("enabled")
            if not isinstance(enabled, bool):
                return 400, {"ok": False, "error": "enabled must be true or false"}
            return self.handoff.set_force(enabled)

        if path == "/api/miner/start":
            self.miner.reset_backoff()
            with self.lock:
                self.rt.setdefault("gpu_sharing", {})["manual_pause"] = False
            self.save_runtime()
            self.miner.set_paused(False)
            if not self.run_miner:
                return 200, {"ok": True, "message": "miner start acknowledged (no-miner mode)"}
            ok, msg = self.miner.start()
            return (200 if ok else 500), {"ok": ok, "message": msg}

        if path == "/api/miner/stop":
            self.miner.desired_running = False
            ok, msg = self.miner.stop(reset_gpu_clocks=True)
            return 200, {"ok": ok, "message": msg}

        if path == "/api/miner/restart":
            if not self.run_miner:
                return 200, {"ok": True, "message": "miner restart acknowledged (no-miner mode)"}
            ok, msg = self.miner.restart()
            return (200 if ok else 500), {"ok": ok, "message": msg}

        if path == "/api/oc":
            from pearl_gpu import normalize_oc, reset_windows_clock_offsets, _effective_oc
            changes = normalize_oc(body)
            fan_controller = getattr(self, "fan", None)
            if fan_controller is not None and not getattr(self._sync_context, "active", False):
                gpus_body = body.get("gpus")
                if isinstance(gpus_body, list):
                    fan_values = [g.get("fan") for g in gpus_body if isinstance(g, dict) and g.get("fan") is not None]
                else:
                    fan_values = [body["fan"]] if body.get("fan") is not None else []
                fan_changes = {}
                if fan_values:
                    fan_changes.update(mode="manual", manual=fan_values)
                if body.get("fan_curve") is not None:
                    fan_changes["curve"] = body["fan_curve"]
                if fan_changes:
                    try:
                        from pearl_fan import normalize as normalize_fan
                        normalize_fan(fan_changes)
                    except (ValueError, TypeError) as e:
                        return 400, {"ok": False, "error": str(e)}
                    fan_controller.configure(fan_changes)
            with self.lock:
                oc = normalize_oc(self.rt.get("oc") or {})
                oc.update(changes)
                self.rt["oc"] = oc
            self.save_runtime()
            try:
                from pearl_common import persist_oc_config
                persist_oc_config(oc)
            except Exception as e:
                log_event("config-err", f"could not save OC to pearl.conf: {e}")
            with self.policy_lock:
                # Never apply mining overclocks while the GPU belongs to AI.
                if self.rt.get("handoff_mode") == "ai" or self.miner.paused or (self.safety and self.safety.blocked()):
                    res = {"ok": True, "note": "OC saved; it will apply when mining starts",
                           "effective": _effective_oc(self.conf(), query_gpus(), oc)}
                else:
                    res = apply_oc(self.conf(), oc)
                    if self.run_miner and self.miner.is_running() and any(k in changes for k in ("core_offset", "mem_offset", "profile")):
                        if os.name == "nt":
                            eff = _effective_oc(self.conf(), query_gpus(), oc)
                            if eff["profile"] != "none":
                                reset_windows_clock_offsets(len(query_gpus()) or 1, targets=eff)
                            else:
                                reset_windows_clock_offsets(len(query_gpus()) or 1)
                        else:
                            self.miner.restart()
            return 200, {"ok": True, "message": "OC saved", "oc": res}

        if path == "/api/display":
            mode = str(body.get("mode") or "").strip().lower()
            if mode not in ("neon", "matrix"):
                return 400, {"error": "mode must be neon or matrix"}
            with self.lock:
                self.rt["display_mode"] = mode
            self.save_runtime()
            return 200, {"ok": True, "display_mode": mode, "message": f"display set to {mode.upper()}"}

        if path == "/api/fan" and getattr(self, "fan", None) is not None:
            try:
                return self.fan.configure(body)
            except (ValueError, TypeError) as e:
                return 400, {"ok": False, "error": str(e)}

        if path == "/api/fan":
            with self.lock:
                fan = dict(self.rt.get("fan") or {"mode": "default"})
                for k in ("mode", "curve", "min", "crit", "manual"):
                    if k in body and body[k] is not None:
                        fan[k] = body[k]
                self.rt["fan"] = fan
            self.save_runtime()
            return 200, {"ok": True, "fan_mode": fan.get("mode"), "fan_curve": fan.get("curve"),
                         "message": "fan settings saved (Windows NVIDIA driver / miner manages fan curve)"}

        if path == "/api/sheet":
            with self.lock:
                self.rt["sheet"] = dict(body)
                if isinstance(body.get("oc"), dict) and body["oc"]:
                    oc = dict(self.rt.get("oc") or {})
                    oc.update(body["oc"])
                    self.rt["oc"] = oc
            self.save_runtime()
            if self.run_miner and not self.miner.paused:
                self.miner.restart()
            return 200, {"ok": True, "message": f"sheet '{body.get('name') or 'custom'}' applied"}

        if path == "/api/miner/version":
            ver = str(body.get("version") or "").strip()
            if body.get("action") == "revert":
                ver = SRBMINER_DEFAULT_VERSION
            if not ver:
                return 400, {"error": "version is required"}
            with self.lock:
                self.rt["miner_version"] = ver
            self.save_runtime()
            if self.run_miner and not self.miner.paused:
                self.miner.restart()
            return 200, {"ok": True, "version": ver, "message": f"miner version set to {ver}"}

        if path == "/api/gpu-sharing":
            if self.rt.get("force_mining") and body.get("manual_pause"):
                log_event("gpu-share", "refused mining pause: Force Mining is enabled")
                return 409, {"ok": False, "force_mining": True,
                             "error": "Force Mining is enabled; turn it off before pausing mining"}
            with self.lock:
                gs = self.rt.setdefault("gpu_sharing", {"auto_pause": True, "manual_pause": False})
                if "auto_pause" in body and body["auto_pause"] is not None:
                    gs["auto_pause"] = bool(body["auto_pause"])
                if "manual_pause" in body and body["manual_pause"] is not None:
                    gs["manual_pause"] = bool(body["manual_pause"])
            self.save_runtime()
            self._apply_gpu_sharing_policy()
            return 200, {"ok": True, "gpu_sharing": dict(gs), "mining_paused": self.miner.paused,
                         "message": "GPU sharing settings updated"}

        if path == "/api/os/switch":
            target = str(body.get("target") or "pearlos-linux").strip().lower()
            if target != "pearlos-linux":
                return 400, {"error": f"unsupported switch target from Windows: {target}"}
            ok, msg = reboot_into_pearlos(self.conf(), dry_run=bool(body.get("dry_run")))
            return (200 if ok else 500), {"ok": ok, "message": msg, "error": None if ok else msg}

        if path == "/api/update":
            try:
                res = run_signed_update(tag=body.get("tag") or "latest")
                return 200, res
            except Exception as e:
                return 500, {"ok": False, "error": str(e)}

        if path in ("/api/safety/ack", "/api/safety/revert"):
            return 200, {"ok": True, "message": "acknowledged"}

        return 400, {"error": "unhandled command"}

    def sync_shared_config(self, sc):
        if not isinstance(sc, dict):
            return False
        try:
            rev = int(sc.get("revision") or 0)
        except (TypeError, ValueError):
            return False
        if rev <= 0:
            return False
        cur = int(load_json(self.rev_file, {}).get("revision") or 0)
        if rev <= cur:
            return False
        settings = sc.get("settings")
        if not isinstance(settings, dict):
            return False
        steps = [
            ("display_mode", "/api/display", lambda v: {"mode": v} if v in ("neon", "matrix") else None),
            ("fan", "/api/fan", lambda v: v if isinstance(v, dict) and v else None),
            ("gpu_sharing", "/api/gpu-sharing", lambda v: v if isinstance(v, dict) and v else None),
            ("oc", "/api/oc", lambda v: v if isinstance(v, dict) and v else None),
            ("sheet", "/api/sheet", lambda v: v if isinstance(v, dict) and v else None),
            ("miner_version", "/api/miner/version", lambda v: {"version": str(v)} if v else None),
        ]
        for key, path, builder in steps:
            if key not in settings:
                continue
            payload = builder(settings[key])
            if payload:
                self._sync_context.active = True
                try:
                    code, _ = self.handle_command("POST", path, payload)
                finally:
                    self._sync_context.active = False
                log_event("sync", f"shared_config rev={rev} {key} -> {code}")
        save_json(self.rev_file, {"revision": rev, "applied_at": time.time()})
        return True

    def resolve_dashboard(self, c, force=False):
        fixed = (c.get("DASHBOARD_URL") or "").strip().rstrip("/")
        if fixed:
            return fixed
        if self.base_url and not force and time.time() - self.base_url_at < 600:
            return self.base_url
        home = (c.get("DASHBOARD_HOME") or DEFAULT_DASHBOARD_HOME).strip()
        try:
            sep = "&" if "?" in home else "?"
            st, j = http_json(f"{home}{sep}t={int(time.time())}", timeout=15)
            if st == 200 and isinstance(j, dict) and str(j.get("url", "")).startswith("https://"):
                self.base_url = j["url"].rstrip("/")
                self.base_url_at = time.time()
        except Exception:
            pass
        return self.base_url

    def report_once(self):
        c = self.conf()
        tok = (c.get("DASHBOARD_TOKEN") or "").strip()
        if not tok or tok.startswith("CHANGE_ME"):
            return 30
        base = self.resolve_dashboard(c)
        if not base:
            raise RuntimeError("dashboard address not found")
        auth = {"Authorization": "Bearer " + tok}
        stats = self.collect_stats()
        try:
            st, resp = http_json(base + "/api/ingest", "POST", {"stats": stats}, auth, timeout=20)
        except Exception:
            st, resp = 0, None
        if st in (0, 404, 502, 503, 520, 521, 522, 523, 524, 530):
            nb = self.resolve_dashboard(c, force=True)
            if nb and nb != base:
                base = nb
                st, resp = http_json(base + "/api/ingest", "POST", {"stats": stats}, auth, timeout=20)
        if st == 401:
            raise PermissionError("dashboard rejected DASHBOARD_TOKEN")
        if st != 200:
            raise RuntimeError(f"ingest HTTP {st}")
        if isinstance(resp, dict) and isinstance(resp.get("shared_config"), dict):
            self.sync_shared_config(resp["shared_config"])

        st, cmds_resp = http_json(base + "/api/commands", headers=auth, timeout=20)
        if st == 200 and isinstance(cmds_resp, dict):
            for cmd in cmds_resp.get("commands") or []:
                code, out = self.handle_command(
                    str(cmd.get("method") or "POST").upper(),
                    str(cmd.get("path") or ""),
                    cmd.get("body") or {},
                )
                try:
                    http_json(
                        base + "/api/commands/result", "POST",
                        {"id": cmd.get("id"), "status": code, "response": out},
                        auth, timeout=20,
                    )
                except Exception:
                    pass
                log_event("cmd", f"{cmd.get('action')} -> {code}")
        if self.last_dash_err:
            log_event("dash", "reconnected to dashboard")
            self.last_dash_err = None
        try:
            return max(5, int(c.get("REPORT_SECONDS") or 10))
        except ValueError:
            return 10

    def supervisor_loop(self):
        while not self.stop_event.is_set():
            try:
                self.handoff.enforce_mining()
                self._apply_gpu_sharing_policy()
                with self.miner.lock:
                    self.miner._record_exit()
                if self.run_miner and self.miner.desired_running and not self.miner.paused and not self.miner.is_running():
                    self.miner.start()
            except Exception as e:
                self.miner.last_error = str(e)
                log_event("error", f"supervisor: {e}")
            self.stop_event.wait(5)

    def reporter_loop(self):
        backoff = 10
        while not self.stop_event.is_set():
            try:
                wait = self.report_once()
                backoff = 10
            except Exception as e:
                msg = str(e)[:160]
                if msg != self.last_dash_err:
                    log_event("dash-err", msg)
                    self.last_dash_err = msg
                wait = backoff
                backoff = min(backoff * 2, 30)
            self.stop_event.wait(wait)


def render_local_neon_html(s):
    mode = s.get("display_mode") or "neon"
    primary = "#00ff41" if mode == "matrix" else "#ff2bd6"
    accent = "#00ff9c" if mode == "matrix" else "#00f0ff"
    bg = "#030a04" if mode == "matrix" else "#0b0418"
    e = html.escape
    hr_ghs = float(s.get("total_hashrate") or 0) / 1e9
    if s.get("mining_paused"):
        badge = f"<span class='badge warn'>PAUSED: {e(s.get('pause_reason') or 'AI active')}</span>"
    elif s.get("pool_connected"):
        badge = "<span class='badge ok'>POOL CONNECTED</span>"
    else:
        badge = "<span class='badge bad'>POOL DISCONNECTED</span>"
    rows = ""
    for g in s.get("gpus") or []:
        rows += (
            f"<tr><td>{e(str(g.get('index')))}</td><td>{e(str(g.get('name')))}</td>"
            f"<td>{e(str(g.get('temp')))} C</td><td>{e(str(g.get('fan')))}%</td>"
            f"<td>{e(str(g.get('power')))} / {e(str(g.get('plimit')))} W</td>"
            f"<td>{e(str(g.get('core')))} MHz</td><td>{e(str(g.get('util')))}%</td></tr>"
        )
    paused_js = "false" if s.get("mining_paused") else "true"
    pause_label = "RESUME MINING" if s.get("mining_paused") else "PAUSE MINING"
    next_mode = "neon" if mode == "matrix" else "matrix"
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="5">
<title>{e(s.get('rig_name') or '3DBRICK')} - VaporwaveOS for Windows</title>
<style>
body{{margin:0;background:{bg};color:#f4eaff;font-family:Consolas,"Courier New",monospace;padding:20px}}
main{{max-width:960px;margin:0 auto}}
.panel{{border:1px solid {primary};border-radius:10px;padding:16px 20px;margin:14px 0;background:rgba(12,6,28,.85);box-shadow:0 0 18px {primary}44}}
h1{{margin:0;color:{primary};letter-spacing:.12em;text-shadow:0 0 12px {primary}}}
.big{{font-size:2.4em;color:{accent};font-weight:bold;text-shadow:0 0 10px {accent}}}
.badge{{display:inline-block;padding:5px 12px;border-radius:999px;border:1px solid currentColor;font-weight:bold;letter-spacing:.08em}}
.ok{{color:#39ff14}}.warn{{color:#ffd600}}.bad{{color:#ff3366}}
table{{width:100%;border-collapse:collapse;margin-top:8px}}
th,td{{padding:7px 10px;border-bottom:1px solid {primary}44;text-align:left}}
th{{color:{accent}}}
button{{background:transparent;color:{accent};border:1px solid {accent};padding:8px 14px;border-radius:6px;cursor:pointer;font-family:inherit;margin-right:8px}}
button:hover{{background:{accent}22}}
</style></head><body><main>
<div class="panel" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
  <div><h1>VAPORWAVEOS FOR WINDOWS // {e(s.get('rig_name') or '3DBRICK')}</h1>
  <div style="opacity:.75;margin-top:4px">{e(s.get('pearlos_version') or VERSION)} &middot; {e(s.get('pool') or '')} &middot; {e(s.get('wallet') or '')}</div></div>
  {badge}
</div>
<div class="panel" style="display:flex;gap:32px;flex-wrap:wrap;align-items:center">
  <div><div style="opacity:.7">HASHRATE</div><div class="big">{hr_ghs:.2f} GH/s</div></div>
  <div><div style="opacity:.7">SHARES A/R</div><div style="font-size:1.5em">{s.get('accepted',0)} / {s.get('rejected',0)}</div></div>
  <div><div style="opacity:.7">AI GPU SHARING</div><div>Auto-Pause: <b>{'ON' if (s.get('gpu_sharing') or {}).get('auto_pause', True) else 'OFF'}</b></div></div>
  <div>
    <button onclick="act('/api/gpu-sharing',{{manual_pause:{paused_js}}})">{pause_label}</button>
    <button onclick="act('/api/display',{{mode:'{next_mode}'}})">{next_mode.upper()}</button>
    <button onclick="act('/api/miner/restart',{{}})">RESTART</button>
  </div>
</div>
<div class="panel"><table><thead><tr><th>#</th><th>GPU</th><th>TEMP</th><th>FAN</th><th>POWER</th><th>CORE</th><th>LOAD</th></tr></thead>
<tbody>{rows or '<tr><td colspan=7>No GPU detected</td></tr>'}</tbody></table></div>
</main><script>
async function act(p,b){{await fetch(p,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(b)}});location.reload();}}
</script></body></html>"""


def make_handler(agent):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, obj):
            body = json.dumps(obj, indent=1).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _handoff(self, method, p):
            denied = pearl_handoff.authorize(self)
            if denied:
                return self._send(*denied)
            routes = {
                ("GET", "/api/ai-handoff/status"): "status",
                ("POST", "/api/ai-handoff/mine"): "mine",
                ("POST", "/api/ai-handoff/ai"): "ai",
            }
            action = routes.get((method, p))
            if not action:
                return self._send(404, {"error": "unknown AI handoff endpoint"})
            client_launch = action == "ai" and self.headers.get("X-Pearl-Client-Launch") == "1"
            if client_launch:
                return self._send(*agent.handoff.request(action, client_launch=True))
            return self._send(*agent.handoff.request(action))

        def do_GET(self):
            p = self.path.split("?")[0].rstrip("/")
            if p == "/api/ai-handoff" or p.startswith("/api/ai-handoff/"):
                return self._handoff("GET", p)
            stats = agent.collect_stats()
            if p in ("/api/stats", "/api"):
                return self._send(200, stats)
            if p == "/healthz":
                return self._send(200, {"ok": True, "os": "pearlos-windows", "version": VERSION,
                                        "force_mining": bool(agent.rt.get("force_mining", False))})
            body = render_local_neon_html(stats).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            p = self.path.split("?")[0].rstrip("/")
            if p == "/api/ai-handoff" or p.startswith("/api/ai-handoff/"):
                return self._handoff("POST", p)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(min(n, 65536)) if n else b"{}"
                body = json.loads(raw.decode("utf-8", "replace") or "{}")
            except Exception:
                return self._send(400, {"error": "invalid JSON"})
            if p == "/api/force-mining":
                denied = pearl_handoff.authorize(self)
                if denied:
                    return self._send(*denied)
            code, res = agent.handle_command("POST", p, body)
            return self._send(code, res)

        def log_message(self, *a):
            pass

    return Handler


def main():
    ap = argparse.ArgumentParser(description="PearlOS for Windows Service")
    ap.add_argument("--no-miner", action="store_true", help="Do not download/start SRBMiner (testing)")
    ap.add_argument("--once", action="store_true", help="Run a single dashboard check-in cycle and exit")
    ap.add_argument("--port", type=int, help="Override local HTTP port")
    args = ap.parse_args()

    try:
        if migrate_gpu_sharing_config():
            log_event("config", "migrated GPU-sharing settings; Hermes and GUI clients ignored")
    except Exception as e:
        log_event("config-err", f"could not migrate pearl.conf; new GPU-sharing rules still apply: {e}")
    agent = PearlWindowsAgent(run_miner=not args.no_miner)
    if os.name == "nt" and not args.no_miner and not args.once:
        agent.enable_safety()
    if args.once:
        agent.report_once()
        return

    c = agent.conf()
    port = args.port or int(c.get("WEB_PORT") or 8080)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(agent))
    srv.daemon_threads = True

    # Migrate previously saved tuning into pearl.conf.
    if agent.rt.get("oc"):
        try:
            from pearl_common import persist_oc_config
            from pearl_gpu import normalize_oc
            persist_oc_config(normalize_oc(agent.rt.get("oc")))
        except Exception as e:
            log_event("config-err", f"could not migrate OC to pearl.conf: {e}")

    for label, init in (
        ("CLI wrapper", pearl_handoff.ensure_cli),
        ("AI handoff token", lambda: pearl_handoff.ensure_token(c)),
    ):
        try:
            init()
        except Exception as e:
            log_event("handoff-err", f"could not initialize {label}: {e}")

    # Clean up miners left behind when an update abruptly restarted the agent.
    if not args.no_miner:
        try:
            from pearl_miner import cleanup_windows_miners
            with agent.miner.lock:
                cleanup_windows_miners()
                if agent.rt.get("handoff_mode") == "ai":
                    from pearl_gpu import reset_clocks
                    reset_clocks(len(query_gpus()) or 1)
        except Exception as e:
            log_event("miner-err", f"startup miner cleanup failed: {e}")

    def migrate_handoff():
        try:
            agent.handoff.migrate()
        except Exception as e:
            log_event("handoff-err", f"could not restore Strata task at startup: {e}")

    if agent.safety is not None:
        threading.Thread(target=agent.safety.run, name="pearl-safety", daemon=True).start()
        try:
            from pearl_fan import FanController
            agent.fan = FanController(agent)
            agent.miner.fan = agent.fan
            threading.Thread(target=agent.fan.run, name="pearl-fan", daemon=True).start()
        except Exception as e:
            log_event("fan-err", f"could not start Windows fan control: {e}")
    threading.Thread(target=migrate_handoff, daemon=True).start()
    threading.Thread(target=agent.supervisor_loop, daemon=True).start()
    threading.Thread(target=agent.reporter_loop, daemon=True).start()
    if os.name == "nt" and not args.no_miner:
        import pearl_tray
        threading.Thread(target=pearl_tray.run_loop, args=(agent.stop_event,), daemon=True).start()
    log_event("service", f"PearlOS Windows {VERSION} listening on 127.0.0.1:{port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        agent.stop_event.set()
        try:
            if agent.fan is not None:
                agent.fan.close()
        finally:
            agent.miner.stop(reset_gpu_clocks=True)


if __name__ == "__main__":
    main()
