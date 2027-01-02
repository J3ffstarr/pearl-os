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
    ("POST", "/api/miner/version"): 180, ("POST", "/api/tune"): 30, ("POST", "/api/safety/ack"): 15, ("POST", "/api/safety/revert"): 30,
}
ALLOWED[("POST", "/api/screen-stream")] = 10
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



def fix_clock():
    """Keep the RTC in UTC (Windows is set to read it as UTC too) and keep the configured timezone."""
    try:
        c = conf()
        tz = (c.get("TIMEZONE") or "America/Edmonton").strip() or "America/Edmonton"
        zone = "/usr/share/zoneinfo/" + tz
        if os.path.exists(zone):
            try:
                tmp = "/etc/localtime.pearl"
                if os.path.lexists(tmp):
                    os.remove(tmp)
                os.symlink(zone, tmp)
                os.replace(tmp, "/etc/localtime")
            except OSError:
                pass
        # Mark the RTC as UTC before reading it.
        try:
            adj = "/etc/adjtime"
            if os.path.exists(adj):
                lines = open(adj, encoding="utf-8", errors="replace").read().splitlines()
                if len(lines) >= 3 and lines[2].strip() == "LOCAL":
                    lines[2] = "UTC"
                    open(adj, "w", encoding="utf-8").write("\n".join(lines) + "\n")
                elif len(lines) < 3:
                    open(adj, "w", encoding="utf-8").write("0.0 0 0.0\n0\nUTC\n")
            else:
                open(adj, "w", encoding="utf-8").write("0.0 0 0.0\n0\nUTC\n")
        except OSError:
            pass
        for cmd in (
            ["hwclock", "--utc", "--hctosys"],
            ["timedatectl", "set-timezone", tz],
            # --adjust-system-clock: take system time from the RTC instead of writing the RTC.
            ["timedatectl", "set-local-rtc", "0", "--adjust-system-clock"],
            ["timedatectl", "set-ntp", "true"],
        ):
            try:
                subprocess.run(cmd, capture_output=True, timeout=10)
            except Exception:
                pass
        try:
            subprocess.run(["systemctl", "enable", "--now", "systemd-timesyncd"], capture_output=True, timeout=10)
        except Exception:
            pass
    except Exception as e:
        log("clock fix failed:", e)


def event_redactor(extra=()):
    """Build a redactor that removes full and partial wallets and credentials."""
    import re
    c = conf()
    wallets = set()
    secrets = set()

    def add_wallet(v):
        for part in re.split(r"[,;\s]+", str(v or "")):
            part = part.strip("\"'[](){}")
            if not part or part.lower() == "redacted":
                continue
            if len(part) >= 4:
                wallets.add(part.lower())
            # A wallet may carry a .worker or /worker suffix.
            for sub in re.split(r"[./]", part):
                if len(sub) >= 8:
                    wallets.add(sub.lower())

    for k, v in c.items():
        ku = k.upper()
        if "WALLET" in ku and v:
            add_wallet(v)
        elif v and any(x in ku for x in ("TOKEN", "PASSWORD", "SECRET")):
            if len(v) >= 4:
                secrets.add(str(v))

    flag = re.compile(r"""(?i)(--?(?:wallet|wallet-cpu|wallet-gpu|user|password|passwd|token)(?:=|\s+))("[^"]*"|'[^']*'|[^\s]+)""")
    address = re.compile(r"(?i)(?<![a-z0-9])(?:prl[0-9a-z]*|bc1[a-z0-9]{4,}|ltc1[a-z0-9]{4,}|bitcoincash:[a-z0-9]+|0x[a-f0-9]{8,})")

    args = list(extra)
    for path in ("/var/lib/pearlos/miner-args", "/run/pearl/miner-args"):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                args.append(f.read())
        except OSError:
            pass

    # N-grams of known wallets let us detect any contiguous fragment cheaply.
    grams = set()
    def learn(text):
        for m in flag.finditer(text):
            key, val = m.group(1).lower(), m.group(2)
            if "password" in key or "passwd" in key or "token" in key:
                val = val.strip("\"'")
                if len(val) >= 4 and val != "[redacted]":
                    secrets.add(val)
            else:
                add_wallet(val)
        for m in address.finditer(text):
            if len(m.group(0)) >= 4:
                add_wallet(m.group(0))
        grams.clear()
        for w in wallets:
            for i in range(max(0, len(w) - 3)):
                grams.add(w[i:i+4])

    for a in args:
        learn(str(a))
    learn("")

    known_count = [len(wallets)]

    def redact(value):
        text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", str(value if value is not None else ""))
        before = len(wallets)
        for m in flag.finditer(text):
            key, val = m.group(1).lower(), m.group(2)
            if "password" not in key and "passwd" not in key and "token" not in key:
                add_wallet(val)
        for m in address.finditer(text):
            add_wallet(m.group(0))
        if len(wallets) != before:
            learn("")

        text = flag.sub(lambda m: m.group(1) + "[redacted]", text)
        text = re.sub(r"""(?i)((?:wallet|password|passwd|token|secret)["']?\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,;]+)""",
                      r"\1[redacted]", text)
        for sec in sorted(secrets, key=len, reverse=True):
            text = text.replace(sec, "[redacted]")
        text = address.sub("[redacted]", text)

        def token(m):
            t = m.group(0)
            low = t.lower()
            # Preserve our own replacement marker.
            if t == "redacted":
                return t
            if len(low) >= 4:
                for i in range(len(low) - 3):
                    if low[i:i+4] in grams:
                        return "[redacted]"
            elif len(low) >= 2:
                # Short fragments at a cut boundary.
                left = m.start() == 0 or text[max(0, m.start()-2):m.start()].endswith(": ") and m.start() < 30
                right = m.end() == len(text)
                if (left or right) and any(low in w for w in wallets):
                    return "[redacted]"
            # Unknown or previous crypto addresses and long credentials.
            if len(t) >= 20 and any(ch.isdigit() for ch in t) and any(ch.isalpha() for ch in t):
                return "[redacted]"
            return t

        return re.sub(r"\[redacted\]|[A-Za-z0-9]+",
                      lambda m: m.group(0) if m.group(0) == "[redacted]" else token(m), text)

    return redact


def diag_events(redact=None):
    """Short redacted miner diagnostics for the dashboard event feed."""
    import re
    out = []
    now = time.time()
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    if redact is None:
        redact = event_redactor()

    def tail(lines, n=260):
        # Redact the complete text before taking an excerpt.
        text = redact(" | ".join(redact(x) for x in lines))
        if len(text) <= n:
            return text
        cut = len(text) - n
        if not text[cut - 1].isspace():
            pos = text.find(" ", cut)
            cut = len(text) if pos < 0 else pos + 1
        return text[cut:]

    def add(kind, msg):
        text = redact(msg)
        if len(text) > 280:
            pos = text.rfind(" ", 0, 280)
            text = text[:pos] if pos > 0 else ""
        out.append({"at": now, "time": stamp, "kind": kind, "msg": redact(text)})

    try:
        active = subprocess.run(["systemctl", "is-active", "pearl-miner"], capture_output=True, text=True, timeout=5).stdout.strip()
        nrest = subprocess.run(["systemctl", "show", "-p", "NRestarts", "--value", "pearl-miner"], capture_output=True, text=True, timeout=5).stdout.strip()
        add("diag", "pearl-miner %s, restarts %s" % (active or "unknown", nrest or "?"))
    except Exception as e:
        add("diag", "miner service query failed: %s" % e)
    args = ""
    for path in ("/var/lib/pearlos/miner-args", "/run/pearl/miner-args"):
        try:
            args = open(path, encoding="utf-8", errors="replace").read().strip()
            if args:
                break
        except Exception:
            pass
    if args:
        safe = redact(args)
        add("diag", "miner args: --pool count %d; %s" % (args.count("--pool"), safe))
    else:
        add("diag", "miner args file not found")
    for path in ("/var/log/pearl/srbminer.log", "/var/log/pearl/pearl.log"):
        try:
            lines = [x.strip() for x in open(path, encoding="utf-8", errors="replace").read().splitlines() if x.strip()]
            # Learn previous wallet addresses from earlier log lines too.
            for line in lines:
                if "--wallet" in line or "prl1" in line:
                    redact(line)
            if lines:
                add("diag", path.rsplit("/", 1)[-1] + ": " + tail(lines[-4:]))
        except Exception:
            pass
    try:
        j = subprocess.run(["journalctl", "-u", "pearl-miner", "-n", "8", "--no-pager", "-o", "cat"],
                           capture_output=True, text=True, timeout=8).stdout
        lines = [x.strip() for x in j.splitlines() if x.strip()]
        if lines:
            add("diag", "journal pearl-miner: " + tail(lines[-4:]))
    except Exception:
        pass
    try:
        smi = subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version,pstate,clocks.gr,power.draw,power.limit",
                              "--format=csv,noheader"], capture_output=True, text=True, timeout=6)
        text = redact((smi.stdout or smi.stderr or "").strip().replace("\n", "; "))
        add("diag", "nvidia-smi: " + (text[:220] or ("exit %s" % smi.returncode)))
    except Exception as e:
        add("diag", "nvidia-smi failed: %s" % e)
    try:
        td = subprocess.run(["timedatectl", "show", "-p", "Timezone", "-p", "LocalRTC", "-p", "NTPSynchronized"],
                            capture_output=True, text=True, timeout=5).stdout.strip().replace("\n", " ")
        add("diag", "clock: " + time.strftime("%Y-%m-%d %H:%M:%S %Z") + " " + td)
    except Exception:
        add("diag", "clock: " + time.strftime("%Y-%m-%d %H:%M:%S %Z"))
    try:
        bc = open("/run/pearl/boot-check.json", encoding="utf-8").read().strip()
        if bc:
            add("boot-check", bc[:260])
    except Exception:
        pass
    return out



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
        redact = event_redactor()
        events = (recent_events() + diag_events(redact))[-40:]
        for e in events:
            if e.get("msg") is not None:
                e["msg"] = redact(e["msg"])
        d["events"] = events
        d["hostname"] = socket.gethostname()
        d["os"] = "pearlos-linux"
        d["screen_view"] = 1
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
            ("display_mode", "/api/display", lambda v: {"mode": v} if v in ("neon", "matrix", "retro", "clock", "graph", "slideshow") else None),
            ("matrix_color", "/api/display", lambda v: {"matrix_color": v} if v in ("green", "red", "blue") else None),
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
        self.screen_conf = c
        self.screen_base = base
        if getattr(self, "screen_enabled", False) and not getattr(self, "screen_thread", None):
            try:
                from importlib.machinery import SourceFileLoader
                m = SourceFileLoader("pearl_screen_view_report", os.path.join(os.path.dirname(os.path.abspath(__file__)), "pearl-screen-view.py")).load_module()
                self.screen_thread = m.start(self)
            except Exception as e:
                log("screen view unavailable:", type(e).__name__)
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
    fix_clock()
    reporter = Reporter()
    reporter.screen_enabled = True
    reporter.loop()
