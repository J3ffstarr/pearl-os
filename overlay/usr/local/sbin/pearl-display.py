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
    bx.top(f"▓▒░ PEARLOS ░▒▓  {theme_name}")
    if os.path.exists("/var/lib/pearlos/wallet-alert"):
        blink = tc(T["bad"]) if frame % 2 == 0 else tc(T["warn"])
        bx.row(f"  {blink}{B}!!! WALLET CHANGED !!!  check WALLET in pearl.conf - if you did not change it, stop the rig{R}")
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
    bx.row(f" {tc(T['dim'])}tty2 (Alt+F2): login   |   web: http://<rig-ip>:{c.get('WEB_PORT', '8080')}   |   config: pearl.conf on PEARLOS   |   THEME=VAPORWAVE / CYBERGREEN / AMBER{R}")
    bx.bottom()
    bg = tc(T["bg"], bg=True)
    return bg + "\033[H" + "\n".join(l + bg + "\033[K" for l in bx.lines) + "\n\033[J" + R

def main():
    interval = max(0.5, float(os.environ.get("PEARL_DISPLAY_INTERVAL", "1")))  # ~1 fps
    once = "--once" in sys.argv
    ping_cache = {"v": None, "t": 0}
    frame = 0
    if not once:
        sys.stdout.write("\033[?25l\033[2J")
    try:
        while True:
            if time.time() - ping_cache["t"] > 15:
                ping_cache["v"] = pool_ping(conf().get("POOL", ""))
                ping_cache["t"] = time.time()
            try:
                out = render(ping_cache, frame)
            except Exception as e:
                out = f"\033[H PearlOS display error: {e}\n"
            sys.stdout.write(out); sys.stdout.flush()
            frame += 1
            if once:
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        pass
    finally:
        if not once:
            sys.stdout.write("\033[?25h\033[0m\n")

if __name__ == "__main__":
    main()
