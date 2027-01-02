#!/usr/bin/env python3
"""PearlOS console display (tty1): HiveOS-style rig status, text only, low priority."""
import json, os, subprocess, sys, time, shutil, socket
from urllib.request import urlopen

R = "\033[0m"; B = "\033[1m"; DIM = "\033[2m"
RED = "\033[31m"; GRN = "\033[32m"; YEL = "\033[33m"; CYN = "\033[36m"; WHT = "\033[97m"; MAG = "\033[35m"

def sh(cmd, timeout=8):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""

def conf():
    path = sh(["/usr/local/sbin/pearl-config-path"], 5).strip() or "/etc/pearl/pearl.conf"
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

def miner():
    try:
        with urlopen("http://127.0.0.1:21550", timeout=3) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None

def num(x):
    try:
        return float(x)
    except Exception:
        return None

def fmt_hash(h):
    h = num(h)
    if h is None:
        return "-"
    for unit in ["H/s", "KH/s", "MH/s", "GH/s", "TH/s", "PH/s"]:
        if h < 1000:
            return f"{h:.2f} {unit}"
        h /= 1000
    return f"{h:.2f} EH/s"

def uptime():
    try:
        s = int(float(open("/proc/uptime").read().split()[0]))
    except Exception:
        return "?"
    d, r = divmod(s, 86400); h, r = divmod(r, 3600); m = r // 60
    return f"{d}d {h:02d}h {m:02d}m"

def fmt_secs(s):
    s = num(s)
    if s is None:
        return ""
    s = int(s); d, r = divmod(s, 86400); h, r = divmod(r, 3600); m = r // 60
    if d: return f"{d}d {h:02d}h {m:02d}m"
    return f"{h:02d}h {m:02d}m"

def gpus():
    out = sh(["nvidia-smi", "--query-gpu=index,name,temperature.gpu,fan.speed,power.draw,clocks.gr,clocks.mem,utilization.gpu",
              "--format=csv,noheader,nounits"])
    rows = []
    for line in out.strip().splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) >= 8 and p[0].isdigit():
            rows.append(dict(zip(["index", "name", "temp", "fan", "power", "core", "mem", "util"], p)))
    # memory / hotspot temps if the driver reports them (nvidia-smi -q)
    q = sh(["nvidia-smi", "-q", "-d", "TEMPERATURE"], 10)
    idx = -1; mem = {}; hot = {}
    for line in q.splitlines():
        s = line.strip()
        if s.startswith("GPU ") and ":" in s and s.split()[1][:8].count(":") >= 1 and "Current" not in s:
            idx += 1
        low = s.lower()
        if ":" in s:
            k, v = [x.strip() for x in s.split(":", 1)]
            kl = k.lower()
            val = v.split()[0] if v else ""
            if "memory current temp" in kl or kl == "memory temp":
                mem[idx] = val
            elif "hot spot" in kl or "hotspot" in kl:
                hot[idx] = val
    for r in rows:
        i = int(r["index"])
        r["memtemp"] = mem.get(i, "")
        r["hotspot"] = hot.get(i, "")
    return rows

def network():
    eth, wifi = [], []
    out = sh(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device"], 6)
    for line in out.strip().splitlines():
        p = line.split(":")
        if len(p) < 3:
            continue
        dev, typ, state = p[0], p[1], p[2]
        ip = ""
        if state.startswith("connected"):
            ip = sh(["nmcli", "-g", "IP4.ADDRESS", "device", "show", dev], 5).strip().split("\n")[0].split("/")[0]
        if typ == "ethernet":
            eth.append((dev, state, ip))
        elif typ == "wifi":
            ssid, sig = "", ""
            if state == "connected":
                for wl in sh(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL", "device", "wifi", "list", "ifname", dev, "--rescan", "no"], 6).splitlines():
                    if wl.startswith("*"):
                        parts = wl.split(":")
                        ssid = ":".join(parts[1:-1]); sig = parts[-1]
            wifi.append((dev, state, ssid, sig, ip))
    return eth, wifi

def pool_ping(pool):
    if not pool:
        return None
    host = pool.split("://")[-1].split("/")[0]
    if host.startswith("["):
        host = host[1:].split("]")[0]
    elif host.count(":") == 1:
        host = host.rsplit(":", 1)[0]
    out = sh(["ping", "-n", "-c", "1", "-W", "2", host], 4)
    for line in out.splitlines():
        if "time=" in line:
            try:
                return float(line.split("time=")[1].split()[0])
            except Exception:
                return None
    return None


# ---- themes (truecolor) ----
def tc(hexs, bg=False):
    h = hexs.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"\033[{48 if bg else 38};2;{r};{g};{b}m"

THEMES = {
    "VAPORWAVE":  {"primary": "#ff2bd6", "secondary": "#9d4edd", "accent": "#00f0ff", "good": "#39ff14",
                   "warn": "#ffe600", "bad": "#ff3860", "text": "#e6e6ff", "dim": "#6c6c99", "border": "#ff2bd6", "bg": "#0a0014"},
    "CYBERGREEN": {"primary": "#39ff14", "secondary": "#00c853", "accent": "#00f0ff", "good": "#39ff14",
                   "warn": "#ffe600", "bad": "#ff3860", "text": "#c8ffc8", "dim": "#3f7f3f", "border": "#39ff14", "bg": "#000a00"},
    "AMBER":      {"primary": "#ffb000", "secondary": "#ff7b00", "accent": "#ffd580", "good": "#ffcc33",
                   "warn": "#ff8800", "bad": "#ff3860", "text": "#ffd27f", "dim": "#8a5a00", "border": "#ffb000", "bg": "#0a0500"},
}
SPARK = "▁▂▃▄▅▆▇█"
RAIN_CHARS = "ﾊﾐﾋｰｳｼﾅﾓﾆｻﾜﾂｵﾘｱﾎﾃﾏｹﾒｴｶｷﾑﾕﾗｾﾈｽﾀﾇﾍ012345789Z:."

def temp_rgb(t, T):
    v = num(t)
    if v is None:
        return T["dim"]
    # green (cool) -> yellow -> red (hot), 40C..85C
    x = max(0.0, min(1.0, (v - 40) / 45))
    if x < 0.5:
        r, g, b = int(57 + (255 - 57) * x * 2), int(255 - (255 - 230) * x * 2), int(20 + 0 * x)
    else:
        y = (x - 0.5) * 2
        r, g, b = 255, int(230 - (230 - 56) * y), int(0 + 96 * y)
    return f"#{r:02x}{g:02x}{b:02x}"

def temp_bar(t, T, width=8):
    v = num(t)
    if v is None:
        return tc(T["dim"]) + "░" * width + R
    fill = int(round(max(0.0, min(1.0, v / 100)) * width))
    col = temp_rgb(v, T)
    return tc(col) + "█" * fill + tc(T["dim"]) + "░" * (width - fill) + R

def visible_len(s):
    import re
    return len(re.sub(r"\033\[[0-9;?]*[A-Za-z]", "", s))

def pad(s, w, right=False):
    s = str(s)
    if len(s) > w:
        s = s[:w]
    return s.rjust(w) if right else s.ljust(w)

def sparkline(hist, T, width=40):
    vals = list(hist)[-width:]
    if not vals:
        return tc(T["dim"]) + "·" * width + R
    mx = max(vals) or 1
    s = ""
    for i, v in enumerate(vals):
        idx = 0 if mx <= 0 else int(round((v / mx) * (len(SPARK) - 1)))
        col = T["accent"] if i < len(vals) - 1 else T["primary"]
        s += tc(col) + SPARK[max(0, min(len(SPARK) - 1, idx))]
    return tc(T["dim"]) + "·" * (width - len(vals)) + R + s + R

def rain(frame, width, T):
    # subtle static-ish digital rain strip, changes slowly with frame
    import random
    rnd = random.Random(frame // 1)
    out = ""
    for i in range(width):
        if rnd.random() < 0.18:
            ch = rnd.choice(RAIN_CHARS)
            col = T["accent"] if rnd.random() < 0.25 else T["secondary"]
            out += tc(col) + ch
        else:
            out += " "
    return out + R

class Box:
    def __init__(self, width, T, frame):
        self.w = width; self.T = T; self.frame = frame; self.lines = []
    def top(self, title=""):
        T = self.T
        t = f" {title} " if title else ""
        left = 2
        right = max(0, self.w - 2 - left - len(t))
        glow = T["secondary"] if self.frame % 2 else T["border"]
        self.lines.append(tc(glow) + "╔" + "═" * left + R + tc(T["primary"]) + B + t + R + tc(glow) + "═" * right + "╗" + R)
    def sep(self, title=""):
        T = self.T
        t = f" {title} " if title else ""
        left = 2
        right = max(0, self.w - 2 - left - len(t))
        self.lines.append(tc(T["border"]) + "╠" + "═" * left + R + tc(T["accent"]) + t + R + tc(T["border"]) + "═" * right + "╣" + R)
    def row(self, content=""):
        T = self.T
        inner = self.w - 2
        vl = visible_len(content)
        if vl > inner:
            content = content  # allow slight overflow rather than breaking escapes
        padn = max(0, inner - vl)
        self.lines.append(tc(T["border"]) + "║" + R + content + " " * padn + tc(T["border"]) + "║" + R)
    def bottom(self):
        T = self.T
        glow = T["secondary"] if self.frame % 2 else T["border"]
        self.lines.append(tc(glow) + "╚" + "═" * (self.w - 2) + "╝" + R)

HIST = []

def render(ping_cache, frame):
    c = conf()
    theme_name = (c.get("THEME") or "VAPORWAVE").upper()
    T = THEMES.get(theme_name, THEMES["VAPORWAVE"])
    m = miner()
    g = gpus()
    eth, wifi = network()
    cols = shutil.get_terminal_size((110, 40)).columns
    W = max(96, min(cols, 120))
    bx = Box(W, T, frame)

    worker = c.get("WORKER_NAME") or socket.gethostname()
    bx.top(f"▓▒░ VAPORWAVEOS ░▒▓  {theme_name}")
    if os.path.exists("/var/lib/pearlos/wallet-alert"):
        blink = tc(T["bad"]) if frame % 2 == 0 else tc(T["warn"])
        bx.row(f"  {blink}{B}!!! WALLET CHANGED !!!  check WALLET in pearl.conf - if you did not change it, stop the rig{R}")
    skind, stxt = safety_banner()
    if skind == "reverted":
        blink = tc(T["bad"]) if frame % 2 == 0 else tc(T["warn"])
        bx.row(f"  {blink}{B}!!! {stxt} !!!{R}")
    elif skind == "probation":
        bx.row(f"  {tc(T['warn'])}{B}* {stxt} (auto-revert on error){R}")
    try:
        ipw = open("/var/lib/pearlos/initial-password").read().strip()
    except Exception:
        ipw = ""
    if ipw:
        bx.row(f"  {tc(T['warn'])}{B}SSH login: user miner   password: {ipw}{R}   {tc(T['dim'])}(random, replaces miner/pearl; change with passwd or SSH_PASSWORD= in pearl.conf){R}")
    bx.row(f" {tc(T['primary'])}{B}◢◤ {worker} ◥◣{R}   {tc(T['dim'])}host{R} {tc(T['text'])}{socket.gethostname()}{R}"
           f"   {tc(T['dim'])}uptime{R} {tc(T['accent'])}{uptime()}{R}   {tc(T['dim'])}{time.strftime('%Y-%m-%d %H:%M:%S')}{R}"
           f"   {rain(frame, 10, T)}")
    nets = []
    for dev, state, ip in eth:
        if state.startswith("connected"):
            nets.append(f"{tc(T['good'])}⬢ Ethernet {dev} {ip}{R}")
        else:
            nets.append(f"{tc(T['dim'])}⬡ Ethernet {dev} {state}{R}")
    for dev, state, ssid, sig, ip in wifi:
        if state == "connected":
            bars = "▂▄▆█"
            sv = int(num(sig) or 0)
            sb = "".join(bars[i] if sv >= (i + 1) * 25 - 5 else " " for i in range(4))
            nets.append(f"{tc(T['good'])}⬢ Wi-Fi {ssid} {sb} {sig}% {ip}{R}")
        else:
            nets.append(f"{tc(T['dim'])}⬡ Wi-Fi {dev} {state}{R}")
    bx.row(f" {tc(T['secondary'])}NET{R}  " + ("   ".join(nets) if nets else f"{tc(T['bad'])}no network devices{R}"))

    total = 0.0; algo = c.get("ALGO", "pearlhash"); acc = rej = 0
    pool = c.get("POOL", ""); per_gpu = {}; connected = False; pool_up = ""
    miner_running = sh(["systemctl", "is-active", "pearl-miner"], 4).strip() == "active"
    if m:
        for a in m.get("algorithms", []) or []:
            hr = a.get("hashrate", {}) or {}
            total += num(hr.get("1min") if hr.get("1min") is not None else hr.get("now")) or 0
            algo = a.get("name") or algo
            sh_ = a.get("shares", {}) or {}
            acc += int(num(sh_.get("accepted")) or 0); rej += int(num(sh_.get("rejected")) or 0)
            p = a.get("pool")
            if isinstance(p, dict):
                pool = p.get("pool") or pool
                connected = bool(p.get("connected", False)) or str(p.get("status", "")).lower() in ("connected", "alive", "ok")
                pool_up = p.get("uptime", p.get("connected_time", ""))
            elif isinstance(p, str):
                pool = p
            for k, v in (hr.get("gpu", {}) or {}).items():
                if k.startswith("gpu"):
                    try: per_gpu[int(k[3:])] = v
                    except Exception: pass
        if not connected and m.get("algorithms") and total > 0:
            connected = True
    HIST.append(total)
    del HIST[:-60]

    bx.sep("HASHRATE")
    bx.row(f"  {tc(T['dim'])}TOTAL{R}  {tc(T['primary'])}{B}{fmt_hash(total):>14}{R}   {tc(T['dim'])}algo{R} {tc(T['accent'])}{algo}{R}"
           f"   {tc(T['dim'])}shares{R} {tc(T['good'])}{acc} accepted{R} / {tc(T['bad'] if rej else T['dim'])}{rej} rejected{R}"
           f"   {tc(T['dim'])}miner{R} {(tc(T['good']) + 'running') if miner_running else (tc(T['bad']) + 'stopped')}{R}")
    bx.row(f"  {tc(T['dim'])}TREND{R}  {sparkline(HIST, T, 40)}")

    ping = ping_cache.get("v")
    pings = f"ping {ping:.0f} ms" if ping is not None else "ping -"
    pulse = frame % 2 == 0
    if connected and total > 0:
        badge_col = T["good"] if pulse else T["accent"]
        dot = "●" if pulse else "◉"
        bx.row(f"  {tc(badge_col)}{B}[ {dot} POOL: CONNECTED ]{R}   {tc(T['text'])}{pool}{R}   {tc(T['accent'])}{pings}{R}"
               f"   {tc(T['dim'])}pool uptime{R} {tc(T['text'])}{fmt_secs(pool_up) or fmt_secs((m or {}).get('mining_time')) or '-'}{R}")
    elif m and connected:
        bx.row(f"  {tc(T['warn'])}{B}[ ◐ POOL: CONNECTED, NO HASHRATE ]{R}   {tc(T['text'])}{pool}{R}   {tc(T['accent'])}{pings}{R}")
    elif m:
        badge_col = T["bad"] if pulse else T["warn"]
        bx.row(f"  {tc(badge_col)}{B}[ ✖ POOL: DISCONNECTED / RECONNECTING ]{R}   {tc(T['text'])}{pool}{R}   {tc(T['accent'])}{pings}{R}")
    else:
        badge_col = T["bad"] if pulse else T["warn"]
        bx.row(f"  {tc(badge_col)}{B}[ ✖ POOL: DISCONNECTED ]{R} {tc(T['dim'])}(miner not responding){R}   {tc(T['text'])}{pool}{R}")

    fi = fan_info()
    fan_txt = f"  {tc(T['accent'])}{B}{fan_label(fi)}{R}"
    if fi["failsafe"]:
        fan_txt += f"   {tc(T['bad']) if frame % 2 == 0 else tc(T['warn'])}{B}!!! FAN FAIL-SAFE: FANS 100% !!! {fi['reason']}{R}"
    bx.row(fan_txt)
    bx.sep("GPUs")
    hdr = (f" {pad('GPU', 4)}{pad('Model', 22)}{pad('Hashrate', 13, True)} {pad('Temp', 6, True)} {pad('', 8)} {pad('Mem/Hot', 7, True)}"
           f"{pad('Fan', 6, True)}{pad('Power', 8, True)}{pad('Core', 7, True)}{pad('MemClk', 7, True)}{pad('Load', 6, True)}")
    bx.row(tc(T["accent"]) + B + hdr + R)
    tot_p = 0.0
    for r in g:
        i = int(r["index"])
        mh = r["memtemp"] or r["hotspot"] or "-"
        try: tot_p += float(r["power"])
        except Exception: pass
        t = r["temp"]
        bx.row(f" {tc(T['secondary'])}{pad(i, 4)}{R}{tc(T['text'])}{pad(r['name'].replace('NVIDIA ', ''), 22)}{R}"
               f"{tc(T['primary'])}{pad(fmt_hash(per_gpu.get(i)) if i in per_gpu else '-', 13, True)}{R} "
               f"{tc(temp_rgb(t, T))}{pad(str(t) + 'C', 6, True)}{R} {temp_bar(t, T, 8)} "
               f"{(tc(temp_rgb(mh, T)) if mh != '-' else tc(T['dim']))}{pad(str(mh) + ('C' if mh != '-' else ''), 7, True)}{R}"
               f"{tc(T['text'])}{pad(str(r['fan']) + '%', 6, True)}{pad(str(r['power']) + 'W', 8, True)}{pad(r['core'], 7, True)}{pad(r['mem'], 7, True)}{pad(str(r['util']) + '%', 6, True)}{R}")
    if not g:
        bx.row(f" {tc(T['dim'])}no NVIDIA GPUs detected{R}")
    else:
        bx.row(f" {pad('', 4)}{tc(T['accent'])}{pad('Total', 22)}{R}{tc(T['primary'])}{B}{pad(fmt_hash(total), 13, True)}{R}"
               f"{'':>25}{tc(T['text'])}{pad(f'{tot_p:.0f}W', 8, True)}{R}")
    bx.sep()
    bx.row(f" {tc(T['dim'])}[F3] Wi-Fi   |   tty2 (Alt+F2): login   |   web: http://<rig-ip>:{c.get('WEB_PORT', '8080')}   |   config: pearl.conf on PEARLOS   |   THEME=VAPORWAVE / CYBERGREEN / AMBER{R}")
    bx.bottom()
    bg = tc(T["bg"], bg=True)
    return bg + "\033[H" + "\n".join(l + bg + "\033[K" for l in bx.lines) + "\n\033[J" + R

def fan_info():
    """Fan mode + fail-safe flag from pearl-fan status (cheap file reads)."""
    info = {"mode": None, "failsafe": False, "reason": ""}
    try:
        with open("/run/pearl/fan-status.json") as f:
            st = json.load(f)
        info["mode"] = st.get("mode")
        if st.get("failsafe"):
            info["failsafe"] = True
            info["reason"] = st.get("reason") or ""
        if time.time() - float(st.get("time", 0)) > 30:
            info["failsafe"] = True
            info["reason"] = info["reason"] or "pearl-fan not reporting"
    except Exception:
        info["failsafe"] = True
        info["reason"] = "pearl-fan not reporting"
    if not info["mode"]:
        try:
            with open("/var/lib/pearlos/fan-control.json") as f:
                info["mode"] = (json.load(f) or {}).get("mode")
        except Exception:
            pass
    info["mode"] = (info["mode"] or conf_cached().get("FAN_MODE") or "auto").lower()
    return info


def safety_info():
    sd = os.environ.get("PEARL_SAFETY_DIR", "/var/lib/pearlos")
    try:
        d = json.load(open(os.path.join(sd, "safety-state.json")))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}

def safety_banner():
    st = safety_info()
    prob = st.get("probation")
    if isinstance(prob, dict) and prob.get("started_at"):
        rem = max(0, int(float(prob.get("duration_s", 600)) - (time.time() - float(prob["started_at"]))))
        return ("probation", f"OC PROBATION {rem//60:02d}:{rem%60:02d}")
    rev = st.get("last_revert")
    if isinstance(rev, dict) and not rev.get("acknowledged"):
        return ("reverted", f"OC REVERTED: {str(rev.get('reason') or 'error')[:50]}")
    return (None, "")

def fan_label(info):
    return {"auto": "FAN AUTO", "manual": "FAN MANUAL", "default": "FAN DEFAULT"}.get(info["mode"], "FAN AUTO")

# ======================= display mode: neon | matrix =======================
# The mode comes from /var/lib/pearlos/display-mode (written by POST /api/display),
# else DISPLAY_MODE= in pearl.conf, else "slideshow". The file is checked every frame,
# so a change from the dashboard shows up within a fraction of a second and the
# miner is never touched. pearl.conf is NOT written by the API on purpose: the
# watchdog restarts the miner whenever pearl.conf changes.
MODE_FILE = os.environ.get("PEARL_DISPLAY_MODE_FILE", "/var/lib/pearlos/display-mode")
MODES = ("neon", "matrix", "retro", "clock", "graph", "slideshow")
MATRIX_FPS = 6.0
STATS_EVERY = 3.0

def _norm_mode(v):
    v = (v or "").strip().lower()
    return v if v in MODES else None

def display_mode(conf_mode=None):
    try:
        with open(MODE_FILE) as f:
            m = _norm_mode(f.read(32))
        if m:
            return m
    except Exception:
        pass
    return _norm_mode(conf_mode) or "slideshow"

_CONF_CACHE = {"t": 0.0, "d": {}}
def conf_cached(max_age=10.0):
    if time.time() - _CONF_CACHE["t"] > max_age:
        _CONF_CACHE["d"] = conf()
        _CONF_CACHE["t"] = time.time()
    return _CONF_CACHE["d"]

def collect_stats():
    """Compact stats for the matrix overlay (same sources as the neon screen)."""
    c = conf_cached()
    m = miner()
    total = 0.0; connected = False
    if m:
        for a in m.get("algorithms", []) or []:
            hr = a.get("hashrate", {}) or {}
            total += num(hr.get("1min") if hr.get("1min") is not None else hr.get("now")) or 0
            p = a.get("pool")
            if isinstance(p, dict):
                connected = bool(p.get("connected", False)) or str(p.get("status", "")).lower() in ("connected", "alive", "ok")
        if not connected and m.get("algorithms") and total > 0:
            connected = True
    out = sh(["nvidia-smi", "--query-gpu=index,temperature.gpu", "--format=csv,noheader,nounits"], 8)
    temps = []
    for line in out.strip().splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) >= 2 and p[0].isdigit():
            temps.append((int(p[0]), num(p[1])))
    try:
        ipw = open("/var/lib/pearlos/initial-password").read().strip()
    except Exception:
        ipw = ""
    return {"name": c.get("WORKER_NAME") or socket.gethostname(), "total": total,
            "connected": bool(connected and total > 0), "miner": m is not None, "temps": temps,
            "wallet_alert": os.path.exists("/var/lib/pearlos/wallet-alert"), "password": ipw,
            "fan": fan_info(),
            "pool": c.get("POOL", "")}

MX_CHARS = "ﾊﾐﾋｰｳｼﾅﾓﾆｻﾜﾂｵﾘｱﾎﾃﾏｹﾒｴｶｷﾑﾕﾗｾﾈｽﾀﾇﾍ0123456789Z*=+-<>|"
# green shades, dark tail -> bright head (truecolor)
MX_SHADES = ["#003b00", "#005f00", "#008f11", "#00b315", "#00d615", "#00ff41", "#7dff9a", "#d8ffe0"]
MX_FG = [f"\033[38;2;{int(h[1:3], 16)};{int(h[3:5], 16)};{int(h[5:7], 16)}m" for h in MX_SHADES]
MX_BG = "\033[48;2;0;0;0m"

class MatrixRain:
    def __init__(self):
        import random
        self.rnd = random.Random()
        self.cols = self.rows = 0
        self.blank = (" ", -1, 0)
        self.acc = []
        self.prev = []      # previous frame: list of rows of (char, shade or -1 for blank, overlay flag)
        self.cur = []
        self.heads = []; self.speeds = []; self.lens = []; self.wait = []
        self.glyphs = []
        self.full = True

    def resize(self, cols, rows):
        if cols == self.cols and rows == self.rows:
            return
        r = self.rnd
        self.cols, self.rows = cols, rows
        self.heads = [int(r.uniform(-rows, rows)) for _ in range(cols)]
        self.acc = [0.0] * cols
        self.speeds = [r.uniform(0.35, 1.0) for _ in range(cols)]
        self.lens = [r.randint(6, max(8, rows // 2)) for _ in range(cols)]
        self.wait = [0] * cols
        self.glyphs = [[r.choice(MX_CHARS) for _ in range(rows)] for _ in range(cols)]
        self.prev = []
        self.full = True

    def step(self):
        r = self.rnd
        rnd = r.random; choice = r.choice; randrange = r.randrange; uni = r.uniform
        rows = self.rows
        heads = self.heads; wait = self.wait; acc = self.acc
        for x in range(self.cols):
            if wait[x] > 0:
                wait[x] -= 1
                continue
            # heads move in whole rows, so between moves only the glyphs change
            acc[x] += self.speeds[x]
            if acc[x] < 1.0:
                if rnd() < 0.08:
                    self.glyphs[x][randrange(rows)] = choice(MX_CHARS)
                continue
            acc[x] -= 1.0
            h = heads[x] + 1
            if h - self.lens[x] > rows:
                h = int(uni(-rows * 0.6, 0))
                self.speeds[x] = uni(0.3, 0.9)
                self.lens[x] = r.randint(6, max(8, rows // 2))
                wait[x] = r.randint(0, 12)
            heads[x] = h
            if rnd() < 0.3:
                self.glyphs[x][randrange(rows)] = choice(MX_CHARS)

    def build(self, overlay):
        """overlay: dict (x, y) -> (char, ansi_color) drawn on top of the rain."""
        cols, rows = self.cols, self.rows
        blank = self.blank
        columns = []
        for x in range(cols):
            g = self.glyphs[x]
            if self.wait[x] > 0:
                columns.append([blank] * rows)
                continue
            head = self.heads[x]; ln = self.lens[x]
            col = [blank] * rows
            inv = 6.0 / max(1, ln)
            for y in range(max(0, head - ln + 1), min(rows - 1, head) + 1):
                d = head - y
                if d < 1:
                    shade = 7
                else:
                    shade = int(5 - d * inv)
                    if shade < 0:
                        shade = 0
                col[y] = (g[y], shade, 0)
            columns.append(col)
        cur = [list(t) for t in zip(*columns)] if cols else []
        for (x, y), o in overlay.items():
            if 0 <= y < rows and 0 <= x < cols:
                cur[y][x] = (o[0], o[1], 1)
        self.cur = cur

    def output(self):
        cols, rows = self.cols, self.rows
        parts = []
        full = self.full or len(self.prev) != rows
        if full:
            parts.append(MX_BG + "\033[2J")
        last_style = None
        fg = MX_FG
        prev = self.prev
        for y in range(rows):
            crow = self.cur[y]
            if not full:
                prow = prev[y]
                if crow == prow:
                    continue
            else:
                prow = None
            x = 0
            ys = str(y + 1)
            while x < cols:
                if not full and crow[x] == prow[x]:
                    x += 1
                    continue
                start = x
                ch, shade, ov = crow[x]
                style = shade if ov else (shade | 16)
                x += 1
                run = [ch]
                while x < cols and (full or crow[x] != prow[x]):
                    ch, shade, ov = crow[x]
                    st = shade if ov else (shade | 16)
                    if st != style:
                        break
                    run.append(ch)
                    x += 1
                if style != last_style:
                    if isinstance(style, str):
                        parts.append(style)
                    elif style & 16:
                        sh_ = style & 15
                        parts.append(fg[sh_] if sh_ < 8 else "")
                    else:
                        parts.append(style)
                    last_style = style
                parts.append("\033[" + ys + ";" + str(start + 1) + "H" + "".join(run))
        self.prev = self.cur
        self.full = False
        return "".join(parts)

def _mx_temp_color(t):
    v = num(t)
    if v is None:
        return "\033[38;2;0;120;40m"
    if v >= 80:
        return "\033[38;2;255;56;96m"
    if v >= 70:
        return "\033[38;2;255;230;0m"
    return "\033[38;2;125;255;154m"

def matrix_box(stats, cols, rows, frame):
    """Return overlay dict for a compact stats box centred on the screen."""
    G = "\033[38;2;0;255;65m"; GB = "\033[1;38;2;160;255;180m"; DIM = "\033[38;2;0;150;50m"
    BG = "\033[48;2;0;10;0m"
    W = min(cols - 2, 46)
    lines = []  # list of list of (text, color)
    name = str(stats.get("name") or "VaporwaveOS")[:W - 4]
    lines.append([(name, GB)])
    lines.append([("HASHRATE  ", DIM), (fmt_hash(stats.get("total")), GB)])
    if stats.get("connected"):
        lines.append([("POOL      ", DIM), ("CONNECTED" if frame % 8 < 6 else "CONNECTED ", "\033[1;38;2;57;255;20m")])
    elif stats.get("miner"):
        lines.append([("POOL      ", DIM), ("DISCONNECTED", "\033[1;38;2;255;56;96m")])
    else:
        lines.append([("POOL      ", DIM), ("DISCONNECTED", "\033[1;38;2;255;56;96m"), (" (miner down)", DIM)])
    temps = stats.get("temps") or []
    vals = [t for _, t in temps if t is not None]
    mx = max(vals) if vals else None
    lines.append([("MAX TEMP  ", DIM), (("-" if mx is None else f"{mx:.0f}C"), _mx_temp_color(mx))])
    if temps:
        per = []
        for i, t in temps:
            per.append((f"G{i} ", DIM))
            per.append((("-" if t is None else f"{t:.0f}C") + "  ", _mx_temp_color(t)))
        # wrap per-GPU temps to the box width
        cur, curlen = [], 0
        for txt, col in per:
            if curlen + len(txt) > W - 4 and cur:
                lines.append(cur); cur, curlen = [], 0
            cur.append((txt, col)); curlen += len(txt)
        if cur:
            lines.append(cur)
    else:
        lines.append([("no NVIDIA GPUs detected", DIM)])
    fi = stats.get("fan") or {}
    if fi:
        fl = [(fan_label(fi), G)]
        if fi.get("failsafe"):
            fl.append(("  FAIL-SAFE 100%", "\033[1;38;2;255;56;96m"))
        lines.append(fl)
    skind, stxt = safety_banner()
    if skind == "reverted":
        lines.append([(stxt[:W - 4], "[1;38;2;255;56;96m")])
    elif skind == "probation":
        lines.append([(stxt[:W - 4], "[1;38;2;255;230;0m")])
    if stats.get("wallet_alert"):
        lines.append([("!!! WALLET CHANGED - CHECK pearl.conf !!!", "\033[1;38;2;255;56;96m")])
    lines.append([("[F3] Wi-Fi", DIM)])
    if stats.get("password"):
        lines.append([("SSH miner / ", DIM), (stats["password"], "\033[1;38;2;255;230;0m")])
    H = len(lines) + 2
    x0 = max(0, (cols - W) // 2)
    y0 = max(0, (rows - H) // 2)
    ov = {}
    def put(x, y, ch, col):
        if 0 <= x < cols and 0 <= y < rows:
            ov[(x, y)] = (ch, BG + col)
    put(x0, y0, "\u2554", G); put(x0 + W - 1, y0, "\u2557", G)
    for x in range(x0 + 1, x0 + W - 1):
        put(x, y0, "\u2550", G); put(x, y0 + H - 1, "\u2550", G)
    put(x0, y0 + H - 1, "\u255a", G); put(x0 + W - 1, y0 + H - 1, "\u255d", G)
    for i, parts in enumerate(lines):
        y = y0 + 1 + i
        put(x0, y, "\u2551", G); put(x0 + W - 1, y, "\u2551", G)
        for x in range(x0 + 1, x0 + W - 1):
            put(x, y, " ", G)
        x = x0 + 2
        for txt, col in parts:
            for ch in txt:
                if x >= x0 + W - 2:
                    break
                put(x, y, ch, col)
                x += 1
    return ov


# ======================= F3 Wi-Fi hotkey =======================
# Linux console sends ESC [ [ C for F3; xterm-style terminals send ESC O R or ESC [ 1 3 ~.
F3_SEQS = (b"\x1b[[C", b"\x1bOR", b"\x1b[13~")
_KB = {"fd": None, "saved": None, "buf": b""}

def quiet_console():
    """Stop kernel messages (e.g. driver notices) from printing over the tty1 display."""
    try:
        with open("/proc/sys/kernel/printk", "w") as f:
            f.write("1 4 1 7\n")
    except Exception:
        pass

def kb_setup():
    """Put tty1 keyboard into cbreak mode so F3 reaches this app (Alt+F1/F2 VT switching still works)."""
    try:
        import termios, tty
        fd = sys.stdin.fileno()
        if not os.isatty(fd):
            return
        _KB["saved"] = termios.tcgetattr(fd)
        tty.setcbreak(fd)
        _KB["fd"] = fd
    except Exception:
        _KB["fd"] = None

def kb_restore():
    try:
        import termios
        if _KB["fd"] is not None and _KB["saved"] is not None:
            termios.tcsetattr(_KB["fd"], termios.TCSADRAIN, _KB["saved"])
    except Exception:
        pass

def kb_f3_pressed():
    """Non-blocking check for F3. Reads only what is already waiting (no busy loop)."""
    fd = _KB["fd"]
    if fd is None:
        return False
    import select
    try:
        while select.select([fd], [], [], 0)[0]:
            data = os.read(fd, 64)
            if not data:
                break
            _KB["buf"] += data
    except Exception:
        return False
    buf = _KB["buf"]
    hit = any(seq in buf for seq in F3_SEQS)
    _KB["buf"] = b"" if hit else buf[-8:]
    return hit

def kb_wait(seconds):
    """Sleep up to `seconds`, returning True early if F3 was pressed."""
    fd = _KB["fd"]
    end = time.monotonic() + seconds
    if fd is None:
        time.sleep(max(0.0, seconds))
        return False
    import select
    while True:
        if kb_f3_pressed():
            return True
        left = end - time.monotonic()
        if left <= 0:
            return False
        try:
            select.select([fd], [], [], min(left, 0.5))
        except Exception:
            time.sleep(min(left, 0.5))

def open_wifi_ui():
    kb_restore()
    sys.stdout.write("\033[0m\033[2J\033[H\033[?25h"); sys.stdout.flush()
    try:
        subprocess.run(["/usr/bin/python3", "/usr/local/sbin/pearl-wifi-ui.py"], timeout=900)
    except Exception:
        pass
    kb_setup()
    _KB["buf"] = b""
    sys.stdout.write("\033[0m\033[2J\033[H\033[?25l"); sys.stdout.flush()

_WAKE = {"v": False}
def _on_hup(signum, frame):
    _WAKE["v"] = True
    _CONF_CACHE["t"] = 0.0

def load_screens():
    from importlib.machinery import SourceFileLoader
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pearl-screens.py")
    loader = SourceFileLoader("pearl_screens", path)
    spec = importlib.util.spec_from_loader("pearl_screens", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def main():
    import signal
    neon_interval = max(0.5, float(os.environ.get("PEARL_DISPLAY_INTERVAL", "1")))  # ~1 fps
    fps = min(10.0, max(1.0, float(os.environ.get("PEARL_MATRIX_FPS", str(MATRIX_FPS)))))
    once = "--once" in sys.argv
    force = None
    if "--matrix" in sys.argv:
        force = "matrix"
    elif "--neon" in sys.argv:
        force = "neon"
    try:
        signal.signal(signal.SIGHUP, _on_hup)
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    except Exception:
        pass
    for arg in sys.argv[1:]:
        if arg.startswith("--mode=") and _norm_mode(arg.split("=", 1)[1]):
            force = _norm_mode(arg.split("=", 1)[1])
    ping_cache = {"v": None, "t": 0}
    frame = 0
    mode = None
    runtime = load_screens().Runtime(__import__("types").SimpleNamespace(**globals()) )
    rain_anim = MatrixRain()
    stats = {"t": 0.0, "d": None}
    sys.stdout.write("\033[?25l\033[2J")
    if not once:
        quiet_console()
        kb_setup()
    try:
        while True:
            if not once and kb_f3_pressed():
                runtime.close_mirror()
                runtime.close_output()
                open_wifi_ui()
                runtime.invalidate()
                rain_anim.full = True
                rain_anim.prev = []
                stats["t"] = 0.0
            t0 = time.monotonic()
            new_mode = force or display_mode(conf_cached(30.0).get("DISPLAY_MODE"))
            if new_mode != mode:
                runtime.set_mode(new_mode)
                mode = new_mode
                sys.stdout.write("\033[0m\033[2J\033[H")
                rain_anim.full = True
                rain_anim.prev = []
                frame = 0
            if os.environ.get("PEARL_DISPLAY_LEGACY") != "1":
                try:
                    runtime.draw(ping_cache)
                except Exception as e:
                    print("[pearl-display] render error:", type(e).__name__, str(e), file=sys.stderr)
                    if once:
                        raise
                frame += 1
                if once:
                    break
                interval = runtime.interval()
                end = time.monotonic() + max(0.0, interval - (time.monotonic() - t0))
                while time.monotonic() < end:
                    if kb_wait(min(0.25, max(0.0, end - time.monotonic()))):
                        runtime.close_mirror()
                        runtime.close_output()
                        open_wifi_ui()
                        runtime.invalidate()
                        break
                    runtime.mirror_tick()
                    if (force or display_mode(conf_cached(30.0).get("DISPLAY_MODE"))) != mode:
                        break
                continue
            if mode == "matrix":
                size = shutil.get_terminal_size((160, 45))
                rain_anim.resize(max(20, size.columns), max(8, size.lines))
                if stats["d"] is None or time.time() - stats["t"] > STATS_EVERY or _WAKE["v"]:
                    try:
                        stats["d"] = collect_stats()
                    except Exception as e:
                        stats["d"] = {"name": "VaporwaveOS", "total": None, "connected": False, "miner": False, "temps": []}
                    stats["t"] = time.time()
                    _WAKE["v"] = False
                rain_anim.step()
                rain_anim.build(matrix_box(stats["d"], rain_anim.cols, rain_anim.rows, frame))
                out = rain_anim.output()
                sys.stdout.write(out); sys.stdout.flush()
                frame += 1
                if once:
                    break
                if kb_wait(max(0.0, 1.0 / fps - (time.monotonic() - t0))):
                    open_wifi_ui()
                    rain_anim.full = True
                    rain_anim.prev = []
                    stats["t"] = 0.0
                continue
            if time.time() - ping_cache["t"] > 15:
                ping_cache["v"] = pool_ping(conf().get("POOL", ""))
                ping_cache["t"] = time.time()
            try:
                out = render(ping_cache, frame)
            except Exception as e:
                out = f"\033[H VaporwaveOS display error: {e}\n"
            sys.stdout.write(out); sys.stdout.flush()
            frame += 1
            if once:
                break
            # wake early if the mode changes
            end = time.monotonic() + neon_interval
            while time.monotonic() < end:
                if kb_wait(min(0.25, max(0.0, end - time.monotonic()))):
                    open_wifi_ui()
                    break
                if (force or display_mode(conf_cached(30.0).get("DISPLAY_MODE"))) != mode:
                    break
    except KeyboardInterrupt:
        pass
    finally:
        runtime.close()
        kb_restore()
        sys.stdout.write("\033[?25h\033[0m\n")

if __name__ == "__main__":
    main()
