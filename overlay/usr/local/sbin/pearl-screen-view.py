#!/usr/bin/env python3
"""On-demand, read-only mirror of the VaporwaveOS display. Idle display only checks a flag."""
import base64, http.client, json, os, re, threading, time, urllib.parse, zlib

DIR = os.environ.get("PEARL_SCREEN_VIEW_DIR", "/run/pearlos-screen-view")
REQUEST = os.path.join(DIR, "request.json")
FRAME = os.path.join(DIR, "frame.json")
MAX_SECONDS = 300
INTERVAL = 1.5


def load_module(name):
    from importlib.machinery import SourceFileLoader
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
    return SourceFileLoader("pearl_" + name.replace("-", "_").replace(".", "_"), path).load_module()


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_json(path, obj):
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    tmp = path + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def valid_session(s):
    return isinstance(s, str) and re.fullmatch(r"[a-f0-9]{16,64}", s) is not None


def active_request():
    r = read_json(REQUEST)
    if not isinstance(r, dict):
        return None
    now = time.monotonic()
    if now >= float(r.get("deadline", 0)) or now >= float(r.get("lease", 0)):
        return None
    return r


def control(body):
    session = body.get("session")
    if not valid_session(session):
        return 400, {"error": "invalid screen session"}
    action = body.get("action", "start")
    if action == "stop":
        cleanup(session)
        return 200, {"ok": True, "streaming": False}
    if action != "start":
        return 400, {"error": "invalid screen action"}
    try:
        duration = max(1.0, min(MAX_SECONDS, float(body.get("duration", MAX_SECONDS))))
    except (TypeError, ValueError):
        return 400, {"error": "invalid duration"}
    now = time.monotonic()
    old = active_request()
    if old and old.get("session") == session:
        return 200, {"ok": True, "streaming": True, "session": session}
    write_json(REQUEST, {"session": session, "deadline": now + duration, "lease": now + 15})
    return 200, {"ok": True, "streaming": True, "session": session}


def cleanup(session=None):
    for p in (REQUEST, FRAME):
        value = read_json(p)
        if value is None and not os.path.exists(p):
            continue
        if session is None or not isinstance(value, dict) or value.get("session") == session:
            try:
                os.unlink(p)
            except OSError:
                pass


def secret_values(c, extra=()):
    secrets = set()
    for k, v in (c or {}).items():
        if v and any(x in k.upper() for x in ("TOKEN", "PASSWORD", "SECRET", "PASSPHRASE", "WIFI_PSK", "WPAPSK")):
            secrets.add(str(v))
    for v in extra:
        if v:
            secrets.add(str(v))
    return sorted((s for s in secrets if len(s) >= 4), key=len, reverse=True)


def redact_rows(grid, secrets, console=False):
    rows = []
    changed = False
    for row in grid:
        text = "".join(str(cell[0] or " ")[:1] for cell in row)
        spans = []
        for s in secrets:
            start = 0
            while True:
                i = text.find(s, start)
                if i < 0:
                    break
                spans.append((i, i + len(s)))
                start = i + len(s)
        if console:
            for m in re.finditer(r"(?i)(?:password|passwd|token|secret|psk)\s*[:=]\s*(\S+)", text):
                spans.append(m.span(1))
            for m in re.finditer(r"(?i)(?:prl[0-9a-z]{6,}|bc1[a-z0-9]{6,}|0x[a-f0-9]{8,})", text):
                spans.append(m.span())
            for m in re.finditer(r"[A-Za-z0-9_\-]{20,}", text):
                t = m.group()
                if any(ch.isdigit() for ch in t) and any(ch.isalpha() for ch in t):
                    spans.append(m.span())
        if spans:
            row = list(row)
            for a, b in spans:
                for i in range(a, min(b, len(row))):
                    row[i] = ("*", row[i][1], row[i][2])
            changed = True
        rows.append(row)
    return rows, changed


def encode(w, h, grid, mode="", color="", source="display", message="", secrets=(), screen=None):
    rows, redacted = redact_rows(grid, secrets, console=source == "console")
    colors = {}
    palette = []

    def idx(col):
        i = colors.get(col)
        if i is None:
            i = len(palette)
            colors[col] = i
            palette.append(col)
        return i

    encoded = []
    for row in rows:
        out = []
        chars = []
        prev = None
        for ch, fg, bg in row:
            pair = (fg, bg)
            if pair != prev:
                if chars:
                    out.append([idx(prev[0]), idx(prev[1]), "".join(chars)])
                chars = []
                prev = pair
            chars.append(ch if isinstance(ch, str) and len(ch) == 1 else " ")
        if chars:
            out.append([idx(prev[0]), idx(prev[1]), "".join(chars)])
        encoded.append(out)
    obj = {"w": w, "h": h, "palette": palette, "rows": encoded, "mode": mode or "",
           "color": color or "", "source": source, "message": message, "redacted": redacted,
           "captured": time.time()}
    if screen:
        obj["screen"] = screen
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    packed = zlib.compress(raw, 1)
    if len(packed) > 44000:
        packed = zlib.compress(raw, 6)
    return base64.b64encode(packed).decode("ascii")


ANSI = ["#000000", "#aa0000", "#00aa00", "#aa5500", "#0000aa", "#aa00aa", "#00aaaa", "#aaaaaa",
        "#555555", "#ff5555", "#55ff55", "#ffff55", "#5555ff", "#ff55ff", "#55ffff", "#ffffff"]


def active_tty():
    try:
        with open("/sys/class/tty/tty0/active", encoding="ascii") as f:
            return f.read(32).strip()
    except OSError:
        return ""


def console_frame(secrets=()):
    tty = active_tty() or "tty1"
    m = re.fullmatch(r"tty(\d+)", tty)
    if m:
        n = int(m.group(1))
        unicode_data = None
        try:
            with open("/dev/vcsu%d" % n, "rb") as f:
                unicode_data = f.read(64000 * 4)
        except OSError:
            pass
        try:
            with open("/dev/vcsa%d" % n, "rb") as f:
                data = f.read(64000 * 2 + 4)
            if len(data) >= 4:
                h, w = data[0], data[1]
                if w and h and len(data) >= 4 + w * h * 2:
                    grid = []
                    for y in range(h):
                        row = []
                        for x in range(w):
                            i = y * w + x
                            ch, attr = data[4 + 2*i], data[5 + 2*i]
                            code = ch
                            if unicode_data and len(unicode_data) >= (i + 1) * 4:
                                code = int.from_bytes(unicode_data[i*4:i*4+4], "little")
                            char = chr(code) if 32 <= code <= 0x10ffff and not 0xd800 <= code <= 0xdfff and code != 127 else " "
                            row.append((char, ANSI[attr & 15], ANSI[(attr >> 4) & 15]))
                        grid.append(row)
                    if any(cell[0] not in (" ", "\x00") for row in grid for cell in row):
                        return encode(w, h, grid, mode="console", source="console",
                                      message="Console (" + tty + ")", secrets=secrets)
        except OSError:
            pass
    return None


class Client:
    """Persistent connection avoids a new TLS handshake for every snapshot."""
    def __init__(self):
        self.conn = None
        self.origin = None

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except OSError:
                pass
        self.conn = None

    def request(self, base, path, token, body=None, timeout=20):
        u = urllib.parse.urlsplit(base)
        if u.scheme not in ("http", "https"):
            raise ValueError("invalid dashboard URL")
        origin = (u.scheme, u.hostname, u.port)
        headers = {"User-Agent": "pearl-report/1.0", "Accept": "application/json",
                   "Authorization": "Bearer " + token}
        data = None
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode()
            headers["Content-Type"] = "application/json"
        prefix = u.path.rstrip("/")
        for attempt in range(2):
            reused = self.conn is not None and self.origin == origin
            if not reused:
                self.close()
                cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
                self.conn = cls(u.hostname, u.port, timeout=timeout)
                self.origin = origin
            try:
                self.conn.timeout = timeout
                if self.conn.sock is not None:
                    self.conn.sock.settimeout(timeout)
                self.conn.request("POST" if body is not None else "GET", prefix + path, body=data, headers=headers)
                r = self.conn.getresponse()
                raw = r.read(1024 * 1024)
                status = r.status
                if r.will_close:
                    self.close()
                try:
                    return status, json.loads(raw.decode() or "null")
                except ValueError:
                    return status, None
            except (OSError, http.client.HTTPException):
                self.close()
                if not reused or attempt:
                    raise
        raise OSError("connection failed")


def stream(reporter, client, base, token, c, command, module=None):
    cmd = command
    body = cmd.get("body") or {}
    session = body.get("session")
    if not valid_session(session):
        return
    if cmd.get("path") != "/api/screen-stream" or cmd.get("method", "POST") != "POST":
        return
    code, out = reporter.run_command(c, cmd)
    try:
        client.request(base, "/api/commands/result", token,
                       {"id": cmd.get("id"), "status": code, "response": out}, timeout=10)
    except Exception:
        pass
    if not 200 <= code < 300:
        return
    secrets = secret_values(c)
    try:
        with open("/var/lib/pearlos/initial-password", encoding="utf-8") as f:
            p = f.read().strip()
            if p:
                secrets = sorted(set(secrets + [p]), key=len, reverse=True)
    except OSError:
        pass
    started = time.monotonic()
    duration = min(MAX_SECONDS, float(body.get("duration", MAX_SECONDS)))
    failures = 0
    try:
        # Give the display a moment to export its first frame.
        for _ in range(8):
            fr = read_json(FRAME)
            if fr and fr.get("session") == session:
                break
            time.sleep(.1)
        while time.monotonic() - started < duration:
            t0 = time.monotonic()
            req = active_request()
            if not req or req.get("session") != session:
                break
            fr = read_json(FRAME)
            fresh = isinstance(fr, dict) and fr.get("session") == session and time.time() - float(fr.get("at", 0)) < 8
            tty = active_tty()
            if fresh and (not tty or tty == "tty1"):
                payload = {"session": session, "data": fr["data"]}
            else:
                console = console_frame(secrets)
                if console:
                    payload = {"session": session, "data": console}
                elif isinstance(fr, dict) and fr.get("session") == session:
                    payload = {"session": session, "data": fr["data"], "stale": True,
                               "message": "Console — display paused; showing last frame"}
                else:
                    payload = {"session": session, "message": "Console — no VaporwaveOS display frame available"}
            # Redact again here if configuration changed since the display read it.
            if payload.get("data") and fresh and secrets:
                payload["data"] = redact_encoded(payload["data"], secrets)
            try:
                st, resp = client.request(base, "/api/rig/screen-frame", token, payload, timeout=10)
                if st == 200 and isinstance(resp, dict):
                    failures = 0
                    if not resp.get("continue"):
                        break
                    req = active_request()
                    if req and req.get("session") == session:
                        req["lease"] = min(req["deadline"], time.monotonic() + 15)
                        write_json(REQUEST, req)
                elif st in (401, 403, 409, 410):
                    break
                else:
                    failures += 1
            except Exception:
                failures += 1
            if failures >= 3:
                break
            time.sleep(max(0.1, INTERVAL - (time.monotonic() - t0)))
    finally:
        cleanup(session)


def decode(data):
    raw = base64.b64decode(data, validate=True)
    d = zlib.decompressobj()
    out = d.decompress(raw, 4 * 1024 * 1024)
    if d.unconsumed_tail or not d.eof:
        raise ValueError("screen frame too large or incomplete")
    return json.loads(out.decode("utf-8"))


def grid_of(obj):
    p = obj["palette"]
    grid = []
    for row in obj["rows"]:
        cells = []
        for fg, bg, text in row:
            f, b = p[fg], p[bg]
            cells.extend((ch, f, b) for ch in text)
        grid.append(cells)
    return grid


def redact_encoded(data, secrets):
    obj = decode(data)
    texts = ["".join(run[2] for run in row) for row in obj["rows"]]
    probes = secrets
    if not any(p in text for text in texts for p in probes):
        return data
    captured = obj.get("captured")
    new = encode(obj["w"], obj["h"], grid_of(obj), obj.get("mode", ""), obj.get("color", ""),
                 obj.get("source", "display"), obj.get("message", ""), secrets, obj.get("screen"))
    result = decode(new)
    result["captured"] = captured
    result["redacted"] = True
    return base64.b64encode(zlib.compress(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode(), 1)).decode()


def listener(reporter):
    client = Client()
    cleanup()
    failures = 0
    completed = None
    while True:
        delay = 1
        try:
            c = getattr(reporter, "screen_conf", None)
            token = (c or {}).get("DASHBOARD_TOKEN", "")
            base = getattr(reporter, "screen_base", None)
            if not token or not base:
                time.sleep(2)
                continue
            st, resp = client.request(base, "/api/rig/screen-wait", token, timeout=60)
            if st == 200 and isinstance(resp, dict):
                failures = 0
                cmd = resp.get("command")
                if cmd:
                    session = (cmd.get("body") or {}).get("session")
                    if session and session != completed:
                        stream(reporter, client, base, token, c, cmd)
                        completed = session
                    else:
                        time.sleep(1)
                continue
            failures += 1
            delay = 60 if st in (401, 403, 404) else min(30, 5 * failures)
        except Exception:
            failures += 1
            client.close()
            delay = min(30, 5 * failures)
        time.sleep(delay)


def start(reporter):
    t = threading.Thread(target=listener, args=(reporter,), name="screen-view", daemon=True)
    t.start()
    return t
