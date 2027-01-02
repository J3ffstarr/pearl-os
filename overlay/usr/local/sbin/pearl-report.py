#!/usr/bin/env python3
"""pearl-report: push this rig's stats to the Pearl Rigs dashboard and run queued commands.

Outbound HTTPS only, so the rig works from any network without Tailscale or port forwarding.
Config (pearl.conf):
  DASHBOARD_TOKEN=   rig token from `sudo pearl-link <CODE>` (service idles until set)
  DASHBOARD_URL=     optional fixed dashboard URL; default: look up the stable address file
  DASHBOARD_HOME=    optional stable address that publishes the current URL (dashboard.json)
  REPORT_SECONDS=    default 10
The local control token never leaves the rig: commands are executed against 127.0.0.1.
"""
import json, os, socket, subprocess, sys, time, urllib.request, urllib.error

sys.path.insert(0, "/usr/local/sbin")
DEFAULT_HOME = "https://pearl-rigs-jeff.netlify.app/dashboard.json"
STATE = "/var/lib/pearlos/report-state.json"
ALLOWED = {
    ("POST", "/api/oc"): 120, ("POST", "/api/miner/restart"): 30, ("POST", "/api/miner/start"): 20,
    ("POST", "/api/miner/stop"): 20, ("POST", "/api/os/switch"): 30, ("POST", "/api/display"): 15,
    ("POST", "/api/fan"): 15, ("POST", "/api/update"): 20, ("POST", "/api/sheet"): 30,
    ("POST", "/api/miner/version"): 180, ("POST", "/api/safety/ack"): 15, ("POST", "/api/safety/revert"): 30,
}
SHARED_REV_FILE = "/var/lib/pearlos/shared-config-rev.json"
UA = "pearl-report/1.0"


def log(*a):
    print("[pearl-report]", *a, flush=True)


def conf():
    path = os.environ.get("PEARL_CONF_PATH")
    if not path:
        try:
            path = subprocess.run(["/usr/local/sbin/pearl-config-path"], capture_output=True, text=True, timeout=5).stdout.strip()
        except Exception:
            path = ""
    path = path or "/etc/pearl/pearl.conf"
    d = {}
    try:
        for line in open(path, encoding="utf-8", errors="replace"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return d


def http(url, method="GET", body=None, headers=None, timeout=15):
    data = None if body is None else json.dumps(body).encode()
    h = {"User-Agent": UA, "Accept": "application/json"}
    if data is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw.decode() or "null")
            except ValueError:
                return r.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw.decode() or "null")
        except Exception:
            return e.code, raw.decode("utf-8", "replace")


def recent_events(n=40):
    out = []
    try:
        with open("/var/log/pearl/net-events.log", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-n:]
        for l in lines:
            try:
                e = json.loads(l)
                if isinstance(e, dict):
                    out.append({k: e.get(k) for k in ("at", "time", "kind", "msg")})
            except ValueError:
                pass
    except Exception:
        pass
    return out


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("1.1.1.1", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None


class Reporter:
    def __init__(self):
        self.base = None
        self.base_at = 0
        self.last_err = None

    def resolve(self, c, force=False):
        fixed = (c.get("DASHBOARD_URL") or "").strip().rstrip("/")
        if fixed:
            return fixed
        if self.base and not force and time.time() - self.base_at < 600:
            return self.base
        home = (c.get("DASHBOARD_HOME") or DEFAULT_HOME).strip()
        try:
            st, j = http(home + ("&" if "?" in home else "?") + "t=%d" % int(time.time()), timeout=15)
            if st == 200 and isinstance(j, dict) and str(j.get("url", "")).startswith("https://"):
                self.base = j["url"].rstrip("/")
                self.base_at = time.time()
        except Exception:
            pass
        return self.base

    def local_stats(self, c):
        port = c.get("WEB_PORT") or "8080"
        headers = {}
        if c.get("STATUS_PASSWORD"):
            import base64
            headers["Authorization"] = "Basic " + base64.b64encode(("miner:" + c["STATUS_PASSWORD"]).encode()).decode()
        try:
            st, d = http(f"http://127.0.0.1:{port}/api/stats", headers=headers, timeout=10)
        except Exception as e:
            st, d = 0, str(e)
        if st != 200 or not isinstance(d, dict):
            d = {"rig": c.get("WORKER_NAME") or socket.gethostname(), "miner_service": "unknown", "stats_error": f"local status HTTP {st}"}
        d["lan_ip"] = lan_ip()
        d["events"] = recent_events()
        d["hostname"] = socket.gethostname()
        d["os"] = "pearlos-linux"
        return d

    def sync_shared_config(self, c, sc):
        try:
            rev = int(sc.get("revision") or 0)
        except (TypeError, ValueError):
            return
        if rev <= 0:
            return
        cur = 0
        try:
            cur = int(json.load(open(SHARED_REV_FILE, encoding="utf-8")).get("revision") or 0)
        except Exception:
            cur = 0
        if rev <= cur:
            return
        settings = sc.get("settings")
        if not isinstance(settings, dict):
            return
        steps = [
            ("display_mode", "/api/display", lambda v: {"mode": v} if v in ("neon", "matrix") else None),
            ("fan", "/api/fan", lambda v: v if isinstance(v, dict) and v else None),
            ("oc", "/api/oc", lambda v: v if isinstance(v, dict) and v else None),
            ("sheet", "/api/sheet", lambda v: v if isinstance(v, dict) and v else None),
            ("miner_version", "/api/miner/version", lambda v: {"version": str(v)} if v else None),
        ]
        all_ok = True
        for key, path, builder in steps:
            if key not in settings:
                continue
            payload = builder(settings[key])
            if not payload:
                continue
            code, _ = self.run_command(c, {"method": "POST", "path": path, "body": payload})
            log(f"shared_config sync rev={rev} {key} -> {code}")
            if not (200 <= code < 300):
                all_ok = False
        if all_ok:
            try:
                os.makedirs(os.path.dirname(SHARED_REV_FILE), exist_ok=True)
                with open(SHARED_REV_FILE + ".tmp", "w", encoding="utf-8") as f:
                    json.dump({"revision": rev, "applied_at": time.time()}, f)
                os.replace(SHARED_REV_FILE + ".tmp", SHARED_REV_FILE)
            except Exception:
                pass

    def run_command(self, c, cmd):
        method = str(cmd.get("method") or "POST").upper()
        path = str(cmd.get("path") or "")
        tmo = ALLOWED.get((method, path))
        if not tmo:
            return 400, {"error": f"command not allowed: {method} {path}"}
        tok = c.get("CONTROL_TOKEN", "")
        if not tok:
            return 403, {"error": "control API disabled on the rig (CONTROL_TOKEN empty)"}
        port = c.get("WEB_PORT") or "8080"
        try:
            return http(f"http://127.0.0.1:{port}{path}", method, cmd.get("body") or {},
                        {"Authorization": "Bearer " + tok}, timeout=tmo)
        except Exception as e:
            return 599, {"error": f"local control call failed: {e}"}

    def cycle(self):
        c = conf()
        tok = c.get("DASHBOARD_TOKEN", "")
        if not tok:
            return 30
        base = self.resolve(c)
        if not base:
            raise RuntimeError("dashboard address not found")
        auth = {"Authorization": "Bearer " + tok}
        stats = self.local_stats(c)
        try:
            st, resp = http(base + "/api/ingest", "POST", {"stats": stats}, auth, timeout=20)
        except Exception:
            st, resp = 0, None
        if st in (0, 404, 502, 503, 520, 521, 522, 523, 524, 530):
            # tunnel URL may have changed: re-resolve once
            nb = self.resolve(c, force=True)
            if nb and nb != base:
                base = nb
                st, resp = http(base + "/api/ingest", "POST", {"stats": stats}, auth, timeout=20)
        if st == 401:
            raise PermissionError("dashboard rejected this rig's token (re-link with pearl-link)")
        if st != 200:
            raise RuntimeError(f"ingest HTTP {st}")
        if isinstance(resp, dict) and isinstance(resp.get("shared_config"), dict):
            self.sync_shared_config(c, resp["shared_config"])
        st, resp = http(base + "/api/commands", headers=auth, timeout=20)
        if st == 200 and isinstance(resp, dict):
            for cmd in resp.get("commands") or []:
                code, out = self.run_command(c, cmd)
                try:
                    http(base + "/api/commands/result", "POST", {"id": cmd.get("id"), "status": code, "response": out},
                         auth, timeout=20)
                except Exception:
                    pass
                log("ran", cmd.get("action"), "->", code)
        if self.last_err:
            log("connected to dashboard again")
            self.last_err = None
        try:
            return max(5, int(c.get("REPORT_SECONDS") or 10))
        except ValueError:
            return 10

    def loop(self):
        backoff = 10
        while True:
            try:
                wait = self.cycle()
                backoff = 10
            except Exception as e:
                msg = str(e)[:160]
                if msg != self.last_err:
                    log("offline:", msg)
                    self.last_err = msg
                wait = backoff
                backoff = min(backoff * 2, 15)
            time.sleep(wait)


if __name__ == "__main__":
    Reporter().loop()
