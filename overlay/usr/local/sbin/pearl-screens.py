#!/usr/bin/env python3
"""Low-overhead PearlOS screens. Grayscale-independent bitmap font; framebuffer or ANSI output."""
import base64, collections, fcntl, importlib.util, json, math, mmap, os, random, struct
import sys, threading, time, urllib.request, urllib.error, zlib
from datetime import datetime
from zoneinfo import ZoneInfo

ESC = chr(27)
MODES = ("neon", "matrix", "retro", "clock", "graph", "slideshow")
COLORS = ("green", "red", "blue")
STATE_DIR = os.environ.get("PEARL_DISPLAY_STATE_DIR", "/var/lib/pearlos")
BLACK = "#000000"
WHITE = "#f4fff7"

def rgb(h):
    return tuple(int(h[i:i+2], 16) for i in (1, 3, 5))

def mix(a, b, t):
    x, y = rgb(a), rgb(b)
    return "#" + "".join("%02x" % round(x[i] + (y[i]-x[i])*t) for i in range(3))

PALETTES = {}
for _name, _main in (("green", "#00ff66"), ("red", "#ff3048"), ("blue", "#278dff")):
    PALETTES[_name] = {
        "main": _main,
        "light": mix(_main, "#ffffff", .55),
        "white": mix(_main, "#ffffff", .90),
        "mid": mix(_main, BLACK, .42),
        "dim": mix(_main, BLACK, .68),
        "dark": mix(_main, BLACK, .84),
        "bg": mix(_main, BLACK, .965),
        "bg2": mix(_main, BLACK, .92),
        "rain": [mix(BLACK, _main, .24), mix(BLACK, _main, .34), mix(BLACK, _main, .45),
                 mix(BLACK, _main, .56), mix(BLACK, _main, .68), mix(BLACK, _main, .82),
                 _main, mix(_main, "#ffffff", .40), "#f5fff8"],
    }

PALETTES["vaporwave"] = {
 "main":"#ff71ce","light":"#ffb6ee","white":"#fff2ff",
 "mid":"#a34ba8","dim":"#682c83","dark":"#3c165d","bg":"#16052b","bg2":"#260b40",
 "rain":["#392052","#52276f","#71338f","#9141ad","#b54cc4","#dc55ce","#ff71ce","#72edff","#fff5ff"]
}

for _p in PALETTES.values():
    _p["halo"] = mix(BLACK, _p["main"], .20)
    _p["halo2"] = mix(BLACK, _p["main"], .08)

# 5 x 7 pixel alphabet.
_F = {
"A":"01110/10001/10001/11111/10001/10001/10001",
"B":"11110/10001/10001/11110/10001/10001/11110",
"C":"01111/10000/10000/10000/10000/10000/01111",
"D":"11110/10001/10001/10001/10001/10001/11110",
"E":"11111/10000/10000/11110/10000/10000/11111",
"F":"11111/10000/10000/11110/10000/10000/10000",
"G":"01111/10000/10000/10111/10001/10001/01111",
"H":"10001/10001/10001/11111/10001/10001/10001",
"I":"11111/00100/00100/00100/00100/00100/11111",
"J":"00111/00010/00010/00010/10010/10010/01100",
"K":"10001/10010/10100/11000/10100/10010/10001",
"L":"10000/10000/10000/10000/10000/10000/11111",
"M":"10001/11011/10101/10101/10001/10001/10001",
"N":"10001/11001/10101/10011/10001/10001/10001",
"O":"01110/10001/10001/10001/10001/10001/01110",
"P":"11110/10001/10001/11110/10000/10000/10000",
"Q":"01110/10001/10001/10001/10101/10010/01101",
"R":"11110/10001/10001/11110/10100/10010/10001",
"S":"01111/10000/10000/01110/00001/00001/11110",
"T":"11111/00100/00100/00100/00100/00100/00100",
"U":"10001/10001/10001/10001/10001/10001/01110",
"V":"10001/10001/10001/10001/10001/01010/00100",
"W":"10001/10001/10001/10101/10101/10101/01010",
"X":"10001/10001/01010/00100/01010/10001/10001",
"Y":"10001/10001/01010/00100/00100/00100/00100",
"Z":"11111/00001/00010/00100/01000/10000/11111",
"0":"01110/10001/10011/10101/11001/10001/01110",
"1":"00100/01100/00100/00100/00100/00100/01110",
"2":"01110/10001/00001/00010/00100/01000/11111",
"3":"11110/00001/00001/01110/00001/00001/11110",
"4":"00010/00110/01010/10010/11111/00010/00010",
"5":"11111/10000/10000/11110/00001/00001/11110",
"6":"01110/10000/10000/11110/10001/10001/01110",
"7":"11111/00001/00010/00100/01000/01000/01000",
"8":"01110/10001/10001/01110/10001/10001/01110",
"9":"01110/10001/10001/01111/00001/00001/01110",
":":"00000/00100/00100/00000/00100/00100/00000",
".":"00000/00000/00000/00000/00000/00110/00110",
"-":"00000/00000/00000/11111/00000/00000/00000",
"/":"00001/00010/00010/00100/01000/01000/10000",
"%":"11001/11010/00010/00100/01000/01011/10011",
" ":"00000/00000/00000/00000/00000/00000/00000",
}
FONT = {k: v.split("/") for k, v in _F.items()}

def num(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None

def fmt(v, suffix="", digits=0):
    v = num(v)
    return "--" + suffix if v is None else f"{v:.{digits}f}" + suffix

def clean(v):
    return "".join(ch if ord(ch) >= 32 and ord(ch) != 127 else " " for ch in str(v))

def read_file(path, limit=128):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read(limit).strip().lower()
    except OSError:
        return ""

def matrix_color(c):
    v = read_file(os.path.join(STATE_DIR, "matrix-color"))
    if v in COLORS:
        return v
    v = str(c.get("MATRIX_COLOR") or "green").lower()
    return v in COLORS and v or "green"

class Canvas:
    def __init__(self, w, h, bg=BLACK):
        self.w, self.h = w, h
        self.g = [[(" ", WHITE, bg)] * w for _ in range(h)]

    def rect(self, x, y, w, h, bg, ch=" ", fg=WHITE):
        x0, x1 = max(0, int(x)), min(self.w, int(x+w))
        if x1 <= x0:
            return
        row = [(ch, fg, bg)] * (x1-x0)
        for yy in range(max(0, int(y)), min(self.h, int(y+h))):
            self.g[yy][x0:x1] = row

    def put(self, x, y, ch, fg, bg=None):
        x, y = int(x), int(y)
        if 0 <= x < self.w and 0 <= y < self.h:
            self.g[y][x] = (ch, fg, self.g[y][x][2] if bg is None else bg)

    def text(self, x, y, s, fg=WHITE, bg=None, limit=None):
        s = clean(s)
        if limit is not None:
            s = s[:max(0, int(limit))]
        if not 0 <= y < self.h:
            return
        for i, ch in enumerate(s):
            self.put(x+i, y, ch, fg, bg)

    def center(self, y, s, fg=WHITE, bg=None, x=0, w=None):
        w = self.w if w is None else w
        s = clean(s)[:max(0, int(w))]
        self.text(int(x + (w-len(s))//2), y, s, fg, bg)

    def panel(self, x, y, w, h, title="", fg=WHITE, bg=BLACK, double=True):
        x, y, w, h = int(x), int(y), int(w), int(h)
        if w < 2 or h < 2:
            return
        self.rect(x, y, w, h, bg)
        tl, tr, bl, br, hz, vt = ("╔","╗","╚","╝","═","║") if double else ("┌","┐","└","┘","─","│")
        self.text(x, y, tl + hz*(w-2) + tr, fg, bg)
        self.text(x, y+h-1, bl + hz*(w-2) + br, fg, bg)
        for yy in range(y+1, y+h-1):
            self.put(x, yy, vt, fg, bg)
            self.put(x+w-1, yy, vt, fg, bg)
        if title:
            self.text(x+3, y, " " + clean(title)[:max(0,w-8)] + " ", fg, bg)

    @staticmethod
    def big_width(s, sx=1):
        return max(0, len(str(s))*6*sx - sx) if sx >= 1 else int(len(str(s))*3)

    def big(self, x, y, s, scale=2, fg=WHITE, bg=None, gradient=None, shadow=None, maxw=None):
        """Pixel text with half-block vertical resolution. scale is horizontal size."""
        s = str(s).upper()
        sx = max(1, int(scale))
        if maxw:
            while sx > 1 and self.big_width(s, sx) > maxw:
                sx -= 1
        sy = sx
        width = self.big_width(s, sx)
        ph = 7 * sy
        pixels = [[False] * width for _ in range(ph)]
        for i, ch in enumerate(s):
            glyph = FONT.get(ch, FONT[" "])
            for gy, row in enumerate(glyph):
                for gx, bit in enumerate(row):
                    if bit == "1":
                        for yy in range(gy*sy, (gy+1)*sy):
                            for xx in range(gx*sx, (gx+1)*sx):
                                pixels[yy][i*6*sx+xx] = True
        self.pixels(x, y, pixels, fg, bg, gradient)
        return width, (ph+1)//2

    def pixels(self, x, y, pixels, fg=WHITE, bg=None, gradient=None):
        if not pixels:
            return
        ph = len(pixels)
        for yy in range(0, ph, 2):
            color = gradient[min(len(gradient)-1, int(yy / max(1, ph) * len(gradient)))] if gradient else fg
            top = pixels[yy]
            bot = pixels[yy+1] if yy+1 < ph else [False]*len(top)
            for xx in range(len(top)):
                a, b = top[xx], bot[xx]
                if a or b:
                    if a and b:
                        self.put(x+xx, y+yy//2, "█", color, bg)
                    else:
                        under = bg if bg is not None else (
                            self.g[y+yy//2][x+xx][2] if 0 <= y+yy//2 < self.h and 0 <= x+xx < self.w else BLACK)
                        self.put(x+xx, y+yy//2, "▀" if a else "▄", color, under)

    def big_center(self, y, s, scale=2, fg=WHITE, bg=None, gradient=None, x=0, w=None):
        w = self.w if w is None else w
        scale = max(1, int(scale))
        while scale > 1 and self.big_width(s, scale) > w:
            scale -= 1
        width = self.big_width(s, scale)
        return self.big(int(x+(w-width)//2), y, s, scale, fg, bg, gradient)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class FarmFeed:
    """Background read-only polling; rendering never waits for the network."""
    def __init__(self, get_conf):
        self.get_conf = get_conf
        self.data = None
        self.updated = 0.0
        self.error = False
        self.base = None
        self.base_at = 0.0
        self.stop = threading.Event()
        self.thread = None
        self.opener = urllib.request.build_opener(NoRedirect())

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self.loop, name="pearl-farm-display", daemon=True)
            self.thread.start()

    def get_json(self, url, token=None):
        if not url.startswith("https://"):
            raise ValueError("dashboard URL must use HTTPS")
        headers = {"User-Agent": "pearl-display/1.0", "Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        with self.opener.open(urllib.request.Request(url, headers=headers, method="GET"), timeout=8) as r:
            raw = r.read(262145)
            if len(raw) > 262144:
                raise ValueError("farm response too large")
            return json.loads(raw.decode())

    def fetch(self):
        c = self.get_conf()
        token = c.get("DASHBOARD_TOKEN", "")
        if not token:
            raise ValueError("rig is not linked")
        base = (c.get("DASHBOARD_URL") or "").rstrip("/")
        if not base:
            if not self.base or time.monotonic()-self.base_at > 600:
                home = c.get("DASHBOARD_HOME") or "https://pearl-rigs-jeff.netlify.app/dashboard.json"
                self.base = str(self.get_json(home).get("url") or "").rstrip("/")
                self.base_at = time.monotonic()
            base = self.base
        data = self.get_json(base + "/api/rig/farm-summary", token)
        if not isinstance(data, dict) or not isinstance(data.get("rigs"), (list, dict)):
            raise ValueError("invalid farm summary")
        self.data = data
        self.updated = time.monotonic()
        self.error = False

    def loop(self):
        while not self.stop.is_set():
            try:
                self.fetch()
                delay = 30
            except Exception:
                self.error = True
                self.base_at = 0
                delay = 15
            self.stop.wait(delay)

    def snapshot(self):
        return self.data, bool(self.data is not None and (self.error or time.monotonic()-self.updated > 90))


KANA = "".join(chr(c) for c in range(0xFF66, 0xFF9E)) + "0123456789"

class Screens:
    def __init__(self, seed=None):
        self.rnd = random.Random(seed)
        self.cols = self.rows = 0
        self.history = collections.deque(maxlen=1200)
        self.frame = 0
        self.drops = []

    def resize(self, cols, rows):
        if (cols, rows) == (self.cols, self.rows):
            return
        self.cols, self.rows = cols, rows
        r = self.rnd
        self.drops = []
        for x in range(cols):
            self.drops.append({
                "y": r.uniform(-rows*.5, rows*1.1),
                "speed": r.uniform(2.0, 11.0),
                "len": r.randint(8, max(9, int(rows*.65))),
                "delay": 0.0,
            })
        self.glyphs = [[r.choice(KANA) for _ in range(cols)] for _ in range(rows)]

    def sample(self, stats, now=None):
        now = time.time() if now is None else now
        h = num(stats.get("hash_ths"))
        if h is not None:
            self.history.append((now, h))

    def step(self, dt):
        r = self.rnd
        for x, d in enumerate(self.drops):
            if d["delay"] > 0:
                d["delay"] -= dt
                continue
            old = int(math.floor(d["y"]))
            d["y"] += d["speed"] * dt
            new = int(math.floor(d["y"]))
            if new != old and 0 <= new < self.rows:
                self.glyphs[new][x] = r.choice(KANA)
            if d["y"] - d["len"] > self.rows:
                d.update(y=-r.uniform(0, self.rows*.35), speed=r.uniform(2.0, 11.0),
                         len=r.randint(8, max(9, int(self.rows*.65))), delay=r.uniform(0, 2.5))
        for _ in range(max(1, self.cols//12)):
            self.glyphs[r.randrange(self.rows)][r.randrange(self.cols)] = r.choice(KANA)

    def localtime(self, stats):
        ts = stats.get("time") or time.time()
        try:
            tz = ZoneInfo(stats.get("timezone") or "America/Edmonton")
        except Exception:
            tz = ZoneInfo("America/Edmonton")
        return datetime.fromtimestamp(ts, tz)

    def strip_height(self):
        return 7 if self.rows >= 45 else (6 if self.rows >= 30 else 3)

    def alerts(self, c, s, y):
        alerts = []
        if s.get("wallet_alert"):
            alerts.append("!!! WALLET CHANGED - CHECK pearl.conf !!!")
        fan = s.get("fan_info") or {}
        if fan.get("failsafe"):
            alerts.append("!!! FAN FAIL-SAFE: " + str(fan.get("reason") or "fans 100%") + " !!!")
        if s.get("safety"):
            alerts.append(str(s["safety"]))
        if s.get("password"):
            alerts.append("SSH miner / " + str(s["password"]))
        if alerts:
            c.center(y, "   |   ".join(alerts), "#ffdf70", "#241800")

    def farm(self, c, farm, stale, accent, name=""):
        h = self.strip_height()
        y = c.h-h
        bg = "#1d0833"
        data = farm or {}
        raw = data.get("rigs") or []
        if isinstance(raw, dict):
            raw = [dict(v, id=v.get("id", k)) for k, v in raw.items() if isinstance(v, dict)]
        rigs = [dict(r) for r in raw if isinstance(r, dict)]
        if not any(str(r.get("id","")).lower() in ("bs4","bs-4") or r.get("type") == "bs4" for r in rigs):
            extra = data.get("bs4")
            if isinstance(extra, dict):
                rigs.append(dict(extra, id="bs4", type="bs4"))

        def find(key):
            for r in rigs:
                ident = str(r.get("id","")).lower().replace("_","-")
                nm = str(r.get("name","")).lower()
                if key == "bs4":
                    if ident in ("bs4","bs-4") or r.get("type") in ("bs4","bs-4","asic","harlo") or "bs-4" in nm:
                        return r
                elif ident == key or nm.replace(" ","-") == key:
                    return r
            return None

        totals = data.get("totals_ths") or {}
        parts = []
        if isinstance(totals, dict):
            for coin, value in totals.items():
                if num(value) is not None:
                    parts.append(f"{coin} {float(value):,.1f} TH/s")
        if not parts and rigs:
            calc = {}
            for r in rigs:
                v = self.rig_hash(r)
                if v is not None:
                    coin = r.get("coin") or ("BCH" if r.get("type") == "bs4" else "PRL")
                    calc[coin] = calc.get(coin, 0)+v
            parts = [f"{coin} {v:,.1f} TH/s" for coin,v in calc.items()]
        profit = data.get("profit_24h")
        if isinstance(profit, dict):
            cad = num(profit.get("cad"))
            ptxt = ("~" if profit.get("estimated") else "") + ("CA" + "$" + f"{cad:,.2f}" if cad is not None else "--")
            if profit.get("stale"):
                ptxt += " (stale)"
            if profit.get("excludes_bs4") and cad is not None:
                ptxt += " PRL"
        else:
            ptxt = "CA" + "$" + f"{float(profit):,.2f}" if num(profit) is not None else "--"
        summary = "FARM TOTAL: " + (" + ".join(parts) if parts else "--") + "    |    24H PROFIT: " + ptxt
        c.panel(0, y, c.w, h, "", accent, bg, double=True)
        left = " VAPORWAVE FARM" + ("  [STALE]" if stale else ("  [WAITING FOR DASHBOARD]" if not farm else "")) + " "
        c.text(2, y, left, "#ffcf58" if stale else accent, bg)
        if len(summary) + len(left) + 10 <= c.w:
            c.text(c.w-len(summary)-3, y, " " + summary + " ", "#ffffff", bg)
        else:
            c.center(y+h-1, " " + summary + " ", "#ffffff", bg)
        keys = [("bottom-rig","Bottom Rig"),("top-rig","Top Rig"),("3dbrick","3DBRICK"),("bs4","BS-4")]
        inner = c.w-2
        for i,(key,label) in enumerate(keys):
            x = 1 + i*inner//4
            end = 1 + (i+1)*inner//4
            w = end-x
            r = find(key)
            if i:
                for yy in range(y+1,y+h-1):
                    c.put(x,yy,"│","#773d91",bg)
            if r is None:
                status, col, hr, temp = "UNAVAILABLE", "#8793a3", None, None
            else:
                hr = self.rig_hash(r)
                temp = r.get("temp", r.get("temp_max"))
                harlo = r.get("harlo") if isinstance(r.get("harlo"),dict) else {}
                if temp is None:
                    temp = harlo.get("temp",harlo.get("temperature"))
                st = str(r.get("status") or "").lower()
                if not r.get("online", hr is not None) or st == "offline":
                    status, col = "OFFLINE", "#ff5268"
                elif hr is None or hr <= 0:
                    status, col = (st.upper() if st and st != "ok" else "IDLE"), "#ffcf58"
                elif st in ("ok","online","mining","connected",""):
                    status, col = "MINING", "#62ed9a"
                else:
                    status, col = st.upper(), "#ffcf58"
                if harlo.get("stale"):
                    status, col = "STALE", "#ffcf58"
            if key == "3dbrick" and str(name).lower() == "3dbrick":
                label += "  *"
            if key == "bs4":
                label = "BS-4" + ("  " + str(r.get("coin")) if r and r.get("coin") else "")
            hashtext = fmt(hr," TH/s",1)
            temptext = fmt(temp,"C") if num(temp) is not None else "--C"
            tc = "#ffcf58" if num(temp) is not None and float(temp) >= 75 else "#dce5ef"
            if num(temp) is not None and float(temp) >= 85:
                tc = "#ff5268"
            if h >= 5:
                n1,n2,n3=(1,3,5) if h==7 else ((1,2,4) if h==6 else (1,2,3))
                c.text(x+2,y+n1,label,"#ffffff",bg,w-3)
                c.text(x+2,y+n2,hashtext,mix(accent,"#ffffff",.35) if r and r.get("online",True) else "#8793a3",bg,w-3)
                if status.startswith("TEMP "):
                    shown="WARM"
                else:
                    shown=status
                c.text(x+2,y+n3,"● "+shown,col,bg,max(1,w-len(temptext)-6))
                c.text(end-len(temptext)-2,y+n3,temptext,tc,bg)
            else:
                c.text(x+1,y+1,f"{label} {hashtext} {status} {temptext}",col,bg,w-2)

    @staticmethod
    def rig_hash(r):
        v = num(r.get("hashrate_ths"))
        if v is not None:
            return v
        harlo = r.get("harlo") if isinstance(r.get("harlo"),dict) else {}
        v = num(harlo.get("hashrate_ths"))
        if v is not None:
            return v
        v = num(r.get("hashrate"))
        if v is None:
            return None
        unit = r.get("hashrate_unit") or ("TH/s" if r.get("type")=="bs4" else "GH/s")
        f = {"H/s":1e-12,"KH/s":1e-9,"MH/s":1e-6,"GH/s":1e-3,"TH/s":1,"PH/s":1000}.get(unit)
        return v*f if f is not None else None

    def pool(self,s):
        if s.get("connected"):
            return "CONNECTED", "#68f5a2"
        if s.get("miner"):
            return "DISCONNECTED", "#ff5268"
        return "MINER DOWN", "#ff5268"

    def metrics(self,c,s,x,y,w,p,bg=None):
        bg = p["bg"] if bg is None else bg
        pool, pc = self.pool(s)
        items = [
            ("TEMP",fmt(s.get("temp"),"C"),p["light"]),
            ("POWER",fmt(s.get("power")," W"),p["light"]),
            ("FAN",fmt(s.get("fan"),"%"),p["light"]),
            ("POOL",pool,pc),
            ("UPTIME",s.get("uptime") or "--",p["light"]),
        ]
        for i,(label,value,color) in enumerate(items):
            xx=x+i*w//len(items)
            ww=x+(i+1)*w//len(items)-xx
            if i:
                for yy in range(y,y+3):
                    c.put(xx,yy,"│",p["dim"],bg)
            c.center(y,label,p["main"],bg,xx,ww)
            c.center(y+2,value,color,bg,xx,ww)

    def render(self,mode,s,farm=None,stale=False,color="vaporwave",elapsed=0.0,glitch=None):
        w,h=self.cols,self.rows
        p=PALETTES.get(color,PALETTES["vaporwave"])
        bottom=h-self.strip_height()
        c=Canvas(w,h)
        active=mode
        if mode=="slideshow":
            seq=[m.strip().lower() for m in str(s.get("slideshow_modes") or "matrix,retro,clock,graph").split(",")]
            seq=[m for m in seq if m in ("matrix","retro","clock","graph")] or ["matrix","retro","clock","graph"]
            interval=max(5.0,num(s.get("slideshow_seconds")) or 15.0)
            idx=int(elapsed//interval)%len(seq)
            active=seq[idx]
        else:
            seq=[];idx=0;interval=15
        if active=="matrix":
            self.matrix(c,s,p,bottom,elapsed,glitch)
        elif active=="retro":
            self.retro(c,s,bottom,elapsed)
        elif active=="clock":
            self.clock(c,s,bottom)
        elif active=="graph":
            self.graph(c,s,bottom)
        elif active=="vaporwave":
            self.vapor_default(c,s,bottom)
        accents={"vaporwave":"#ff71ce","matrix":p["main"],"retro":"#ff71ce","clock":"#ff71ce","graph":"#01cdfe"}
        accent=accents.get(active,p["main"])
        self.alerts(c,s,bottom-1)
        if mode=="slideshow":
            nxt=seq[(idx+1)%len(seq)]
            remain=max(1,math.ceil(interval-(elapsed%interval)))
            label=f" VAPORWAVEOS  //  SLIDESHOW  {idx+1}/{len(seq)}   {active.upper()}   >   next: {nxt.upper()} in {remain}s "
            c.rect(0,0,w,1,"#35104f")
            c.center(0,label,"#f5e6ff","#35104f")
        self.farm(c,farm,stale,accent,s.get("name",""))
        return c

    def matrix(self,c,s,p,bottom,elapsed,glitch=None):
        w=c.w
        shades=p["rain"]
        cells={}
        for x in range(w):
            d=self.drops[x]
            if d["delay"]>0:
                continue
            head=int(math.floor(d["y"]))
            ln=d["len"]
            for y in range(max(0,head-ln+1),min(bottom-1,head)+1):
                dist=head-y
                if dist==0: shade=8
                elif dist==1: shade=7
                else: shade=max(0,6-int((dist-2)*7/max(1,ln-2)))
                ch=self.glyphs[y][x]
                key=(ch,shade)
                cell=cells.get(key)
                if cell is None:
                    halo=p["halo"] if shade==8 else (p["halo2"] if shade==7 else BLACK)
                    cell=(ch,shades[shade],halo)
                    cells[key]=cell
                c.g[y][x]=cell

        cycle=elapsed%24.0
        scale=2 if w>=120 else 1
        wordw=Canvas.big_width("VAPORWAVE",scale)
        if cycle < 12:
            fade=max(.1,min(1.0,(cycle+.6)/1.5,(12-cycle)/2.0))
            for k in range(2):
                if k==0:
                    rx=max(2,int(w*.06)); ry=2 if bottom<40 else 3
                else:
                    rx=max(2,w-wordw-int(w*.06)); ry=max(2,bottom-7*scale//2-3)
                c.big(rx,ry,"VAPORWAVE",scale,mix(BLACK,p["light"],fade))

        hw=142 if w>=200 else min(w-4,max(76,int(w*.82)))
        hw=min(hw,w-4)
        compact=bottom<36
        hh=15 if compact else 21
        if bottom>=55:
            hh=29
        hh=min(hh,bottom-2)
        hx=(w-hw)//2
        hy=max(1,(bottom-hh)//2)
        bg=p["bg"]
        flick=(self.frame%64 in (31,32)) if glitch is None else glitch
        border=p["light"] if flick else p["main"]
        c.panel(hx,hy,hw,hh,f"VAPORWAVEOS  //  {s.get('name','3DBRICK')}",border,bg,True)
        c.panel(hx+1,hy+1,hw-2,hh-2,"",p["dark"],bg,False)
        c.text(hx+3,hy+2,"LIVE HASHRATE",p["main"],bg)
        gpu=str(s.get("gpu") or "GPU")
        c.text(hx+hw-3-len(gpu),hy+2,gpu,p["main"],bg)
        hs=fmt(s.get("hash_ths"),"",1)
        avail=hw-10
        bs=3 if hh>=29 else (1 if compact else 2)
        while bs>1 and (Canvas.big_width(hs,bs)+12>avail or (7*bs+1)//2+11>hh):
            bs-=1
        bh=(7*bs+1)//2
        by=hy+4 + (1 if hh>=29 else 0)
        bw=Canvas.big_width(hs,bs)
        bx=hx+(hw-bw-11)//2
        grad=[p["white"],p["light"],p["light"],p["main"],p["main"],p["main"],p["light"]]
        c.big(bx,by,hs,bs,p["light"],bg,gradient=grad)
        c.text(bx+bw+3,by+max(0,bh//2),"TH/s",p["main"],bg)
        sep=by+bh+1
        c.text(hx+3,sep,"─"*(hw-6),p["dim"],bg)
        foot=hy+hh-3
        metric_y=sep+1+max(0,(foot-(sep+1)-3)//2)
        self.metrics(c,s,hx+3,metric_y,hw-6,p,bg)
        c.center(foot,f"SHARES  {s.get('accepted',0)} accepted  /  {s.get('rejected',0)} rejected     |     [F3] Wi-Fi",p["main"],bg,hx+2,hw-4)
        if flick:
            for yy in (hy+3,hy+hh-4,hy+5):
                for xx in range(hx,min(hx+4,w)):
                    c.put(xx,yy,self.rnd.choice(KANA),p["white"],bg)
                for xx in range(hx+hw-4,hx+hw):
                    c.put(xx,yy,self.rnd.choice(KANA),p["light"],bg)

    def retro(self,c,s,bottom,elapsed):
        w=c.w;h=bottom
        bg="#190733"
        c.rect(0,0,w,h,bg)
        r=random.Random(42)
        for i in range(w//2):
            x=r.randrange(w);y=r.randrange(max(1,h-8))
            col=["#ffffff","#6b67b5","#ff71ce","#55d9ff"][i%4]
            c.put(x,y,"+" if i%11==0 else ".",col,bg)
        scale=3 if h>=50 and w>=180 else (2 if w>=120 else 1)
        y=2 if h>=45 else 1
        _,hh=c.big_center(y,"VAPORWAVE ARCADE",scale,"#ff71ce",bg,
                          gradient=["#fff5ff","#ffe29a","#ffb5e9","#ff71ce","#ff71ce","#c77dff","#b967ff"])
        y+=hh+1
        c.center(y,"*  1UP  "+str(s.get("name","3DBRICK")).upper()+"  *   MINING ADVENTURE   *   STAGE 01  *","#70e6ff",bg)
        y+=2
        ph=max(12,min(h-y-6,32))
        lx=max(2,w//20);panelw=w-2*lx
        c.panel(lx,y,panelw,ph,"PLAYER SCORE","#70e6ff","#2b0d46",False)
        for xx in (lx,lx+panelw-1):
            for yy in (y,y+ph-1):
                c.put(xx,yy,"█","#ff5d8f",bg)
        hs=fmt(s.get("hash_ths"),"",1)
        sc=4 if h>=55 and w>=200 else (3 if h>=45 and w>=150 else (2 if h>=30 else 1))
        while sc>1 and ((7*sc+1)//2 > ph-10 or Canvas.big_width(hs,sc)>panelw*.60):
            sc-=1
        score_y=y+3
        c.center(y+1,"HASHRATE SCORE","#ff71ce","#2b0d46")
        bw,_=c.big_center(score_y,hs,sc,"#ffffff","#2b0d46",
                          gradient=["#ffffff","#ffffff","#b7f7ff","#70e6ff","#70e6ff","#55b8ff","#55b8ff"],
                          x=lx+2,w=panelw-4)
        invader1=["00100000100","00010001000","00111111100","01101110110",
                  "11111111111","10111111101","10100000101","00011011000"]
        invader2=invader1[:6]+["00110001100","01001010010"]
        sprite=invader1 if int(elapsed)%2==0 else invader2
        spx=2 if w>=120 else 1
        side=(panelw-bw)//2
        while spx>1 and (8*spx//2 > ph-11 or 11*spx > side-10):
            spx-=1
        pix=[]
        for row in sprite:
            line=[]
            for b in row:line += [b=="1"]*spx
            pix += [line[:]]*spx
        sw=len(pix[0])
        leftx=lx+(side-sw)//2
        rightx=lx+panelw-side+(side-sw)//2
        c.pixels(leftx,score_y,pix,"#ff5d8f","#2b0d46")
        c.pixels(rightx,score_y,pix,"#05ffa1","#2b0d46")
        sy=score_y+(7*sc+1)//2+1
        c.center(sy,"T E R A H A S H E S   /   S E C O N D","#ff71ce","#2b0d46")
        my=max(sy+2,min(y+ph-4,sy+6))
        pool,pc=self.pool(s)
        vals=[("HEAT",fmt(s.get("temp"),"C")),("POWER",fmt(s.get("power")," W")),
              ("FAN",fmt(s.get("fan"),"%")),("POOL","ONLINE" if s.get("connected") else pool),
              ("TIME",s.get("uptime") or "--")]
        colors=["#ff71ce","#ff8f70","#70e6ff","#05ffa1","#e9a6ff"]
        for i,(lab,val) in enumerate(vals):
            xx=lx+2+i*(panelw-4)//5
            ww=(panelw-4)//5
            c.center(my,lab,colors[i],"#2b0d46",xx,ww)
            c.center(my+2,val,"#ffffff","#2b0d46",xx,ww)
        ground=h-3
        self.vapor_grid(c,max(y+ph+2,h-8),h-1)
        bonus=f"♥  SHARES {s.get('accepted',0)}   ♥   REJECTED {s.get('rejected',0)}   ♥"
        if ground-1>y+ph:
            c.center(y+ph,bonus,"#ffe66d",bg)

    def vapor_background(self,c,h,bg):
        for y in range(h):
            t=y/max(1,h-1)
            c.rect(0,y,c.w,1,mix(bg,"#35104f",.12+.65*math.sin(t*math.pi)))

    def vapor_sun(self,c,cx,cy,rx,ry):
        # Draw at half-cell vertical resolution for a smoother sunset.
        for y in range(cy-ry//2,cy+ry//2+2):
            if not (0<=y<c.h):continue
            for x in range(cx-rx,cx+rx+1):
                if not (0<=x<c.w):continue
                vals=[]
                for half in (0,1):
                    py=(y-cy)*2+half
                    inside=((x-cx)/max(1,rx))**2+(py/max(1,ry))**2<=1
                    stripe=py>ry*.12 and (py%6 in (4,5))
                    vals.append(inside and not stripe)
                if not any(vals):continue
                t=max(0,min(1,((y-cy)*2+ry)/max(1,2*ry)))
                col=mix("#fff08a","#ff71ce",min(1,t*1.4)) if t<.72 else mix("#ff71ce","#c35cff",(t-.72)/.28)
                under=c.g[y][x][2]
                if all(vals):c.put(x,y,"█",col,under)
                elif vals[0]:c.put(x,y,"▀",col,under)
                else:c.put(x,y,"▄",col,under)

    def vapor_overlay(self,before,c):
        # Preserve gradient backgrounds between foreground glyphs.
        for y,row in enumerate(c.g):
            for x,cell in enumerate(row):
                if cell is not before[y][x] and cell[2]=="#130426":
                    row[x]=(cell[0],cell[1],before[y][x][2])

    def vapor_grid(self,c,start,h):
        if h-start<2:return
        for y in range(max(0,start),h):
            t=(y-start+2)/(h-start+1)
            rowbg=mix("#190733","#10021f",(y-start)/max(1,h-start))
            horiz=y==start or (y-start) in (2,5,9,14,20)
            c.rect(0,y,c.w,1,rowbg,"─" if horiz else " ","#a84bb5")
            for k in range(-12,13):
                x=int(c.w/2+k*(c.w/12)*t)
                ch="┼" if horiz else ("/" if k<0 else ("\\" if k>0 else "|"))
                c.put(x,y,ch,"#e65fc4",rowbg)

    def vapor_default(self,c,s,h):
        w=c.w;bg="#130426"
        self.vapor_background(c,h,bg)
        c.rect(0,0,w,2,"#2b0d46")
        c.text(3,1,"VAPORWAVEOS  //  "+str(s.get("name","3DBRICK")),"#ff8cde","#2b0d46")
        now=self.localtime(s)
        right=now.strftime("%A  %H:%M").upper()
        c.text(max(3,w-len(right)-3),1,right,"#01e5ff","#2b0d46")
        c.text(3,2,"═"*(w-6),"#a84bb5")

        horizon=max(36,h-12)
        if h>=45:
            self.vapor_sun(c,int(w*.76),horizon-16,int(w*.17),28)
        self.vapor_grid(c,horizon,h-1)

        title_scale=3 if w>=180 and h>=45 else 1
        _,th=c.big(10,6,"VAPORWAVE",title_scale,"#ff71ce",None,
                   gradient=["#fff4ff","#ffe0fa","#ffb3ee","#ff71ce","#ff71ce","#d35ee8","#a855f7"])
        c.big(10,6+th+1,"OS",title_scale,"#01e5ff",None,
              gradient=["#c4ffff","#8ffaff","#52efff","#01e5ff","#01cce8","#36b6ff","#8c8cff"])

        hx=8;hy=6+2*th+5
        hw=min(w-16,max(70,int(w*.48)))
        panelbg="#1b0730"
        ph=max(12,min(22,horizon-hy-2))
        c.panel(hx,hy,hw,ph,"LIVE HASHRATE","#ff71ce",panelbg,True)
        hs=fmt(s.get("hash_ths"),"",1)
        scale=3 if ph>=18 else 2
        while scale>1 and Canvas.big_width(hs,scale)+15>hw:scale-=1
        bw,bh=c.big(hx+4,hy+2,hs,scale,"#01e5ff",panelbg,
                    gradient=["#eaffff","#b8ffff","#71f5ff","#01e5ff","#01e5ff","#36b6ff","#a78bfa"])
        c.text(hx+7+bw,hy+2+max(0,bh-2),"TH/s","#b8ffff",panelbg)
        pool,pc=self.pool(s)
        c.text(hx+4,hy+ph-3,f"POOL {pool}    |    {s.get('accepted',0)} accepted shares","#f0dcff",panelbg,hw-8)

        metrics=[("GPU TEMP",fmt(s.get("temp"),"C")),("POWER",fmt(s.get("power")," W")),
                 ("FAN",fmt(s.get("fan"),"%")),("UPTIME",str(s.get("uptime") or "--"))]
        gap=2;mw=(w-16-gap*3)//4
        my=horizon+1
        mh=max(4,h-my-2)
        for i,(label,value) in enumerate(metrics):
            x=8+i*(mw+gap)
            c.panel(x,my,mw,mh,label,"#01e5ff" if i%2 else "#ff71ce",panelbg,False)
            c.center(my+mh//2,value,"#fff0ff",panelbg,x+1,mw-2)

    def clock(self,c,s,bottom):
        w=c.w;h=bottom;bg="#130426"
        self.vapor_background(c,h,bg)
        background=[row[:] for row in c.g]
        now=self.localtime(s)
        tm=now.strftime("%H:%M")
        scale=max(1,min((w-12)//29,int((h*.43)*2/7),8))
        clockh=(7*scale+1)//2
        hs=fmt(s.get("hash_ths"),"",1)
        hscl=max(1,min((w-35)//max(1,len(hs)*6),int((h*.23)*2/7),5))
        hsh=(7*hscl+1)//2
        total=clockh+hsh+10
        y=max(3,(h-total)//2)
        c.big_center(y,tm,scale,"#ffffff",bg,
                     gradient=["#ffffff","#ffffff","#ffd6f4","#ffb5e9","#f58ddd","#df70df","#b967ff"])
        y+=clockh+1
        date=now.strftime("%A, %B %d").replace(" 0"," ").upper()
        c.center(y,date+"   •   "+str(s.get("timezone") or "America/Edmonton").split("/")[-1].replace("_"," ").upper(),"#cbb5f5",bg)
        y+=2
        c.text(max(4,w//8),y,"─"*(w-2*max(4,w//8)),"#71359c",bg)
        y+=2
        bw=Canvas.big_width(hs,hscl)
        us=max(1,hscl//2)
        uw=Canvas.big_width("TH/S",us)
        while hscl>1 and bw+uw+5>w-6:
            hscl-=1;us=max(1,hscl//2);bw=Canvas.big_width(hs,hscl);uw=Canvas.big_width("TH/S",us)
        x=(w-(bw+uw+5))//2
        _,bh=c.big(x,y,hs,hscl,"#01cdfe",bg)
        c.big(x+bw+5,y+max(0,bh-(7*us+1)//2),"TH/S",us,"#01cdfe",bg)
        y+=max(hsh,bh)+2
        pool,pc=self.pool(s)
        line=f"{s.get('name','3DBRICK')}     {fmt(s.get('temp'),'C')}     {fmt(s.get('power'),' W')}     FAN {fmt(s.get('fan'),'%')}     POOL {pool}     UP {s.get('uptime') or '--'}"
        c.center(min(h-2,y),line,"#f2dcff",bg)
        self.vapor_overlay(background,c)
        c.text(3,1,"VAPORWAVEOS  //  WALL CLOCK","#01e5ff")
        grid=min(h-1,y+3)
        self.vapor_grid(c,grid,h-1)

    def graph(self,c,s,bottom):
        w=c.w;h=bottom;bg="#130426"
        c.rect(0,0,w,h,bg)
        accent="#01cdfe"
        c.text(3,1,"VAPORWAVEOS  //  LIVE HASHRATE",accent,bg)
        now=self.localtime(s)
        right=str(s.get("name","3DBRICK"))+"   "+now.strftime("%H:%M:%S")
        c.text(max(3,w-len(right)-3),1,right,"#ead7ff",bg)
        hs=fmt(s.get("hash_ths"),"",1)
        sc=2 if h>=40 else 1
        _,bh=c.big(3,3,hs,sc,"#e8fbff",bg)
        bw=Canvas.big_width(hs,sc)
        c.text(4+bw,3+max(0,bh-2),"TH/s now",accent,bg)
        vals=[v for _,v in self.history]
        avg=sum(vals)/len(vals) if vals else None
        stats=[("AVERAGE",fmt(avg,"",1)),("MINIMUM",fmt(min(vals) if vals else None,"",1)),
               ("MAXIMUM",fmt(max(vals) if vals else None,"",1))]
        start=max(bw+22,w//2)
        sw=max(1,(w-start-3)//3)
        for i,(lab,val) in enumerate(stats):
            xx=start+i*sw
            c.text(xx,3,lab,"#b69bd6",bg)
            c.text(xx,5,val+" TH/s","#e8fbff",bg)
        gx=12;gy=max(8,3+bh+2)
        gy2=h-6
        gw=w-gx-4
        gh=max(3,gy2-gy)
        c.panel(1,gy-1,w-2,gh+3,"","#ff71ce",bg,False)
        if vals:
            lo=min(vals);hi=max(vals)
            spread=max(2.0,hi-lo)
            step=10**math.floor(math.log10(spread))
            if spread/step<2:step/=5
            elif spread/step<5:step/=2
            lo=max(0,math.floor((lo-spread*.25)/step)*step)
            hi=math.ceil((hi+spread*.25)/step)*step
            if hi<=lo:hi=lo+1
        else:
            lo,hi=0,400
        for k in range(5):
            yy=gy+round(k*(gh-1)/4)
            val=hi-(hi-lo)*k/4
            c.text(2,yy,f"{val:8.1f}","#cbb5f5",bg)
            c.text(gx,yy,"·"*gw,"#492266",bg)
        if self.history:
            hist=list(self.history)
            t0,t1=hist[0][0],hist[-1][0]
            ph=gh*2
            columns=[None]*gw
            points=[]
            for i,(t,v) in enumerate(hist):
                xx=round((t-t0)/max(.001,t1-t0)*(gw-1)) if t1>t0 else round(i/max(1,len(hist)-1)*(gw-1))
                yy=round((hi-v)/(hi-lo)*(ph-1))
                points.append((xx,max(0,min(ph-1,yy))))
            if len(points)==1:
                columns[-1]=(points[0][1],points[0][1])
            for j in range(1,len(points)):
                xa,ya=points[j-1];xb,yb=points[j]
                for xx in range(xa,xb+1):
                    yy=round(ya+(yb-ya)*(xx-xa)/max(1,xb-xa))
                    prev=columns[xx]
                    columns[xx]=(min(prev[0],yy),max(prev[1],yy)) if prev else (yy,yy)
            for xx,seg in enumerate(columns):
                if seg is None:continue
                a,b=seg
                for row in range(gh):
                    top=a<=row*2<=b
                    bot=a<=row*2+1<=b
                    if top or bot:
                        fillbg="#40155e" if row*2+1>b else bg
                        c.put(gx+xx,gy+row,"█" if top and bot else ("▀" if top else "▄"),
                              "#c5fbff" if xx==gw-1 else accent,fillbg)
                    elif row*2>b:
                        c.put(gx+xx,gy+row,"█","#40155e",bg)
            def stamp(t):
                try:return datetime.fromtimestamp(t,ZoneInfo(s.get("timezone") or "America/Edmonton")).strftime("%H:%M:%S")
                except Exception:return "--"
            c.text(gx,gy+gh,stamp(t0),"#cbb5f5",bg)
            c.center(gy+gh,"TH/s over time"+("  • simulated preview history" if s.get("preview_history") else ""),"#cbb5f5",bg)
            c.text(gx+gw-8,gy+gh,stamp(t1),"#cbb5f5",bg)
        else:
            c.center(gy+gh//2,"Collecting hashrate samples...","#cbb5f5",bg)
        pool,pc=self.pool(s)
        c.center(h-2,f"TEMP {fmt(s.get('temp'),'C')}     POWER {fmt(s.get('power'),' W')}     FAN {fmt(s.get('fan'),'%')}     POOL {pool}     UP {s.get('uptime') or '--'}","#f2dcff",bg)


def load_module(path,name):
    from importlib.machinery import SourceFileLoader
    loader=SourceFileLoader(name,path)
    spec=importlib.util.spec_from_loader(name,loader)
    mod=importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod

def make_boot_splash(cols,rows):
    asset=load_module(os.path.join(os.path.dirname(os.path.abspath(__file__)),"pearl-boot-splash.py"),"pearl_boot_splash")
    data=zlib.decompress(base64.b64decode(asset.DATA))
    c=Canvas(cols,rows,"#100320")
    xs=[min(asset.WIDTH-1,int(x*asset.WIDTH/max(1,cols))) for x in range(cols)]
    colors=asset.PALETTE
    for y in range(rows):
        top=min(asset.HEIGHT-1,int((2*y)*asset.HEIGHT/max(1,2*rows)))*asset.WIDTH
        bot=min(asset.HEIGHT-1,int((2*y+1)*asset.HEIGHT/max(1,2*rows)))*asset.WIDTH
        row=c.g[y]
        for x,sx in enumerate(xs):
            a=colors[data[top+sx]];b=colors[data[bot+sx]]
            row[x]=(" ",a,a) if a==b else ("▀",a,b)
    # Replace downsampled small lettering with crisp console text.
    def clear(x0,y0,x1,y1):
        for yy in range(int(y0*rows),int(y1*rows)+1):
            for xx in range(int(x0*cols),int(x1*cols)):
                col=mix("#100320","#63216f",yy/max(1,rows*.72))
                c.put(xx,yy," ",col,col)
    clear(.055,.415,.43,.49)
    clear(.055,.55,.46,.69)
    text_scale=2 if cols>=180 and rows>=50 else 1
    title="" 
    c.text(int(cols*.066),int(rows*.44),"MINING  /  Pearl (PRL)","#01e5ff",
           mix("#100320","#63216f",.44/.72))
    px=int(cols*.066);py=int(rows*.57)
    pw=min(cols-px-2,max(30,int(cols*.36)))
    c.panel(px,py,pw,max(3,int(rows*.08)),"","#ff71ce","#1b062b",False)
    c.center(py+max(1,int(rows*.08)//2),"Starting VaporwaveOS...","#ffffff","#1b062b",px+1,pw-2)
    return c


class Framebuffer:
    """Cached bitmap rendering directly to the Linux framebuffer; update changed runs only."""
    def __init__(self, device="/dev/fb0", glyphs=None, test=None):
        import ctypes
        self.tty=None
        self.closed=False
        if test is None:
            class Bitfield(ctypes.Structure):
                _fields_=[("offset",ctypes.c_uint32),("length",ctypes.c_uint32),("msb_right",ctypes.c_uint32)]
            class Var(ctypes.Structure):
                _fields_=[(n,ctypes.c_uint32) for n in
                          ("xres","yres","xres_virtual","yres_virtual","xoffset","yoffset","bits_per_pixel","grayscale")]+[
                          ("red",Bitfield),("green",Bitfield),("blue",Bitfield),("transp",Bitfield),
                          ("rest",ctypes.c_uint32*20)]
            class Fix(ctypes.Structure):
                _fields_=[("id",ctypes.c_char*16),("smem_start",ctypes.c_ulong),("smem_len",ctypes.c_uint32),
                          ("type",ctypes.c_uint32),("type_aux",ctypes.c_uint32),("visual",ctypes.c_uint32),
                          ("xpanstep",ctypes.c_uint16),("ypanstep",ctypes.c_uint16),("ywrapstep",ctypes.c_uint16),
                          ("line_length",ctypes.c_uint32),("mmio_start",ctypes.c_ulong),("mmio_len",ctypes.c_uint32),
                          ("accel",ctypes.c_uint32),("capabilities",ctypes.c_uint16),("reserved",ctypes.c_uint16*2)]
            self.fd=os.open(device,os.O_RDWR)
            try:
                v=Var();f=Fix()
                fcntl.ioctl(self.fd,0x4600,v,True)
                fcntl.ioctl(self.fd,0x4602,f,True)
                if v.bits_per_pixel not in (16,24,32) or f.visual not in (2,3):
                    raise OSError("unsupported framebuffer format")
                self.width,self.height=v.xres,v.yres
                self.bpp=v.bits_per_pixel//8
                self.stride=f.line_length
                self.fields=[(v.red.offset,v.red.length),(v.green.offset,v.green.length),(v.blue.offset,v.blue.length)]
                self.xoffset,self.yoffset=v.xoffset,v.yoffset
                length=self.stride*max(v.yres_virtual,v.yres+v.yoffset)
                if f.smem_len:length=min(length,f.smem_len)
                self.mem=mmap.mmap(self.fd,length,mmap.MAP_SHARED,mmap.PROT_READ|mmap.PROT_WRITE)
            except Exception:
                os.close(self.fd)
                raise
        else:
            self.width,self.height=test[:2]
            self.fd=test[2]
            self.bpp=4;self.stride=self.width*4
            self.fields=[(16,8),(8,8),(0,8)]
            self.xoffset=self.yoffset=0
            self.mem=mmap.mmap(self.fd,self.stride*self.height,mmap.MAP_SHARED,mmap.PROT_READ|mmap.PROT_WRITE)

        # Keep a consistent logical console on 4K displays.
        self.scale=2 if self.width>=3000 and self.height>=1600 else 1
        self.cw=8*self.scale;self.ch=16*self.scale
        self.cols=self.width//self.cw;self.rows=self.height//self.ch
        self.ox=(self.width-self.cols*self.cw)//2+self.xoffset
        self.oy=(self.height-self.rows*self.ch)//2+self.yoffset
        if glyphs is None:
            glyphs=load_module(os.path.join(os.path.dirname(os.path.abspath(__file__)),"pearl-screen-font.py"),"pearl_screen_font").GLYPHS
        self.glyphs=glyphs
        self.cache={}
        self.prev=None
        self.was_active=True
        black=self.pixel(BLACK)
        self.mem[:] = black * (len(self.mem) // self.bpp)

    def pixel(self,color):
        v=0
        for channel,(offset,length) in zip(rgb(color),self.fields):
            v|=(channel>>(8-length))<<offset if length<=8 else (channel<<(length-8))<<offset
        return v.to_bytes(self.bpp,"little")

    def tile(self,cell):
        cached=self.cache.get(cell)
        if cached is not None:return cached
        ch,fg,bg=cell
        f=self.pixel(fg);b=self.pixel(bg)
        rows=self.glyphs.get(ch) or self.glyphs["?"]
        out=[]
        for bits in rows:
            if bits==0:line=b*8
            elif bits==255:line=f*8
            else:line=b"".join(f if bits&(128>>x) else b for x in range(8))
            if self.scale>1:
                line=b"".join((f if bits&(128>>x) else b)*self.scale for x in range(8))
            out.extend([line]*self.scale)
        if len(self.cache)>3000:
            self.cache.clear()
        result=tuple(out)
        self.cache[cell]=result
        return result

    def invalidate(self):
        self.prev=None

    def present(self,c,check_vt=True):
        if check_vt:
            active=read_file("/sys/class/tty/tty0/active")
            if active and active!="tty1":
                self.was_active=False
                return 0
            if not self.was_active:
                self.prev=None
                self.was_active=True
        prev=self.prev
        if prev is not None and (len(prev)!=c.h or len(prev[0])!=c.w):
            prev=None
        changed=0
        mem=self.mem
        for y in range(min(c.h,self.rows)):
            row=c.g[y]
            old=prev[y] if prev is not None else None
            if old==row:continue
            w=min(c.w,self.cols)
            if old is None:
                a,b=0,w
            else:
                a=0
                while a<w and row[a]==old[a]:a+=1
                b=w
                while b>a and row[b-1]==old[b-1]:b-=1
            if a>=b:continue
            x=a
            while x<b:
                if old is not None:
                    while x<b and row[x]==old[x]:
                        x+=1
                if x>=b:break
                start=x
                x+=1
                if old is None:
                    x=b
                else:
                    end=x
                    while x<b:
                        if row[x]!=old[x]:
                            end=x+1
                        elif x-end>=3:
                            break
                        x+=1
                    x=end
                tiles=[self.tile(row[z]) for z in range(start,x)]
                changed+=x-start
                base=(self.oy+y*self.ch)*self.stride+(self.ox+start*self.cw)*self.bpp
                if len(tiles)==1:
                    lines=tiles[0]
                    for py in range(self.ch):
                        off=base+py*self.stride
                        data=lines[py]
                        mem[off:off+len(data)]=data
                else:
                    for py in range(self.ch):
                        data=b"".join([t[py] for t in tiles])
                        off=base+py*self.stride
                        mem[off:off+len(data)]=data
        self.prev=[row[:] for row in c.g]
        return changed


    def close(self):
        if self.closed:return
        self.closed=True
        try:self.mem.close()
        finally:os.close(self.fd)

class Terminal:
    """ANSI fallback for headless tests and systems without a framebuffer."""
    def __init__(self,stream=None):
        self.stream=stream or sys.stdout
        self.prev=None
        self.font_loaded=False

    def invalidate(self):
        self.prev=None

    def load_font(self):
        # On a real Linux VT, install a bitmap font containing the needed katakana.
        if self.font_loaded:return
        self.font_loaded=True
        try:
            if not os.ttyname(self.stream.fileno()).startswith("/dev/tty"):return
            glyphs=load_module(os.path.join(os.path.dirname(os.path.abspath(__file__)),"pearl-screen-font.py"),"pearl_screen_font_console").GLYPHS
            items=list(glyphs.items())
            if len(items)>256:
                items=items[:256]
            count=256
            header=struct.pack("<8I",0x864AB572,0,32,1,count,16,16,8)
            body=b"".join(bytes(g) for _,g in items)+bytes(16*(count-len(items)))
            table=b"".join(ch.encode()+b"\xff" for ch,_ in items)+b"\xff"*(count-len(items))
            path="/run/pearl/screen-font.psf"
            os.makedirs(os.path.dirname(path),exist_ok=True)
            with open(path,"wb") as f:f.write(header+body+table)
            import subprocess
            subprocess.run(["setfont","-C",os.ttyname(self.stream.fileno()),path],capture_output=True,timeout=5)
        except Exception:
            pass

    def present(self,c):
        full=self.prev is None or len(self.prev)!=c.h or (self.prev and len(self.prev[0])!=c.w)
        out=[ESC+"[2J"] if full else []
        last=None
        codes={}
        def code(fg,bg):
            k=(fg,bg)
            if k not in codes:
                f=rgb(fg);b=rgb(bg)
                codes[k]=f"{ESC}[0;38;2;{f[0]};{f[1]};{f[2]};48;2;{b[0]};{b[1]};{b[2]}m"
            return codes[k]
        for y,row in enumerate(c.g):
            if not full and row==self.prev[y]:continue
            x=0
            while x<c.w:
                if not full and row[x]==self.prev[y][x]:
                    x+=1;continue
                out.append(f"{ESC}[{y+1};{x+1}H")
                while x<c.w and (full or row[x]!=self.prev[y][x]):
                    ch,fg,bg=row[x]
                    k=(fg,bg)
                    if k!=last:
                        out.append(code(fg,bg));last=k
                    out.append(ch)
                    x+=1
        self.stream.write("".join(out));self.stream.flush()
        self.prev=c.g

    def close(self):
        if self.font_loaded:
            try:
                import subprocess
                subprocess.run(["setfont","-C",os.ttyname(self.stream.fileno()),
                                "/etc/console-setup/cached_Uni2-Fixed16.psf.gz"],capture_output=True,timeout=5)
            except Exception:
                pass


_MIRROR_REQUEST=os.path.join(os.environ.get("PEARL_SCREEN_VIEW_DIR","/run/pearlos-screen-view"),"request.json")

class Runtime:
    def __init__(self, display):
        self.d=display
        self.screens=Screens()
        self.feed=FarmFeed(lambda: display.conf_cached(30.0))
        self.feed.start()
        self.output=None
        self.last_stats=0.0
        self.stats={}
        self.last_frame=time.monotonic()
        self.started=time.monotonic()
        self.mode=None
        self.last_render=0.0
        self.fb_failed=False
        self.legacy=None
        self.legacy_at=0.0

    def collect(self):
        d=self.d
        c=d.conf_cached(30.0)
        m=d.miner()
        total=0.0;accepted=rejected=0;connected=False
        if m:
            for a in m.get("algorithms",[]) or []:
                hr=a.get("hashrate",{}) or {}
                v=hr.get("1min") if hr.get("1min") is not None else hr.get("now")
                total+=num(v) or 0.0
                shares=a.get("shares",{}) or {}
                accepted+=int(num(shares.get("accepted")) or 0)
                rejected+=int(num(shares.get("rejected")) or 0)
                p=a.get("pool")
                if isinstance(p,dict):
                    connected=connected or bool(p.get("connected",False)) or str(p.get("status","")).lower() in ("connected","alive","ok")
            if not connected and m.get("algorithms") and total>0:
                connected=True
        text=d.sh(["nvidia-smi","--query-gpu=name,temperature.gpu,power.draw,fan.speed","--format=csv,noheader,nounits"],5)
        temps=[];powers=[];fans=[];names=[]
        for line in text.strip().splitlines():
            parts=[p.strip() for p in line.split(",")]
            if len(parts)>=4:
                names.append(parts[0].replace("NVIDIA GeForce ",""))
                for arr,val in ((temps,parts[1]),(powers,parts[2]),(fans,parts[3])):
                    n=num(val)
                    if n is not None:arr.append(n)
        try:
            with open("/var/lib/pearlos/initial-password") as f:password=f.read().strip()
        except OSError:
            password=""
        _,safety=d.safety_banner()
        s={"name":c.get("WORKER_NAME") or d.socket.gethostname(),"hash_ths":total/1e12,
           "connected":connected,"miner":m is not None,
           "temp":max(temps) if temps else None,"power":sum(powers) if powers else None,
           "fan":max(fans) if fans else None,"gpu":names[0] if len(names)==1 else (f"{len(names)} GPUs" if names else "No GPU"),
           "accepted":accepted,"rejected":rejected,"uptime":d.uptime(),
           "timezone":c.get("TIMEZONE") or "America/Edmonton",
           "fan_info":d.fan_info(),"safety":safety,
           "wallet_alert":os.path.exists("/var/lib/pearlos/wallet-alert"),"password":password,
           "slideshow_modes":c.get("DISPLAY_SLIDESHOW_MODES") or "matrix,retro,clock,graph",
           "slideshow_seconds":c.get("DISPLAY_SLIDESHOW_SECONDS") or 15}
        self.stats=s
        self.screens.sample(s)

    def open_output(self):
        if self.output is not None:return
        c=self.d.conf_cached(30.0)
        backend=os.environ.get("PEARL_DISPLAY_BACKEND") or c.get("DISPLAY_BACKEND") or "auto"
        is_tty1=False
        try:
            is_tty1=os.ttyname(sys.stdout.fileno())=="/dev/tty1"
        except Exception:
            pass
        if not self.fb_failed and backend!="terminal" and (is_tty1 or backend=="framebuffer"):
            try:
                self.output=Framebuffer()
                if is_tty1:
                    try:
                        sys.stdout.write(ESC+"[0m"+ESC+"[2J"+ESC+"[H"+ESC+"[?25l")
                        sys.stdout.flush()
                        fcntl.ioctl(sys.stdout.fileno(),0x4B3A,1)  # KDSETMODE, KD_GRAPHICS
                        self.output.tty_graphics=True
                    except OSError:
                        pass
                sys.stdout.write(ESC+"[0m"+ESC+"[2J"+ESC+"[H"+ESC+"[?25l")
                sys.stdout.flush()
                return
            except Exception as e:
                print("[pearl-display] framebuffer unavailable:",type(e).__name__,file=sys.stderr)
                self.fb_failed=True
        self.output=Terminal()
        self.output.load_font()

    def set_mode(self,mode):
        self.close_output()
        self.mode=mode
        self.started=time.monotonic()
        self.last_render=0.0
        self.legacy=None

    def interval(self):
        c=self.d.conf_cached(30.0)
        mode=self.mode
        if mode=="slideshow":
            seq=[m.strip().lower() for m in str(c.get("DISPLAY_SLIDESHOW_MODES") or "matrix,retro,clock,graph").split(",")]
            seq=[m for m in seq if m in ("matrix","retro","clock","graph")] or ["matrix","retro","clock","graph"]
            interval=max(5.0,num(c.get("DISPLAY_SLIDESHOW_SECONDS")) or 15.0)
            mode=seq[int((time.monotonic()-self.started)//interval)%len(seq)]
        if mode=="matrix":
            fps=num(os.environ.get("PEARL_MATRIX_FPS")) or num(c.get("DISPLAY_FPS")) or 4.0
            return 1.0/max(1.0,min(8.0,fps))
        if mode=="retro":return .5
        return 1.0 if mode=="clock" else 2.0

    def legacy_canvas(self,c,ping_cache):
        import re
        now=time.monotonic()
        if self.legacy is None or now-self.legacy_at>=3:
            self.legacy=self.d.render(ping_cache,self.screens.frame)
            self.legacy_at=now
        fg="#e6e6ff";bg="#0a0014"
        x=y=1
        for tok in re.split("(" + ESC + r"\[[0-9;?]*[A-Za-z])",self.legacy):
            if not tok:continue
            if tok.startswith(ESC+"["):
                cmd=tok[-1];arg=tok[2:-1]
                if cmd=="H":
                    ps=[int(v or 1) for v in arg.split(";")] if arg else [1,1]
                    x,y=0,0
                elif cmd=="m":
                    ps=[int(v or 0) for v in arg.split(";")] if arg else [0]
                    i=0
                    while i<len(ps):
                        v=ps[i]
                        if v==0:
                            fg="#e6e6ff";bg="#0a0014"
                        elif v in (38,48) and i+4<len(ps) and ps[i+1]==2:
                            color="#%02x%02x%02x"%tuple(ps[i+2:i+5])
                            if v==38:fg=color
                            else:bg=color
                            i+=4
                        i+=1
                continue
            for ch in tok:
                if ch=="\n":
                    x=0;y+=1
                elif ch=="\r":
                    x=0
                else:
                    if 0<=y<c.h-self.screens.strip_height()-1 and 0<=x<c.w:
                        c.put(x,y,ch,fg,bg)
                    x+=1

    def boot_splash(self,cols,rows):
        marker="/run/pearlos-vaporwave-splash"
        if self.__dict__.get("_boot_splash_checked",False):
            return
        self._boot_splash_checked=True
        try:
            if "--once" in sys.argv or os.ttyname(sys.stdout.fileno())!="/dev/tty1":
                return
            if os.path.exists(marker):
                return
        except (OSError,ValueError):
            return
        try:
            active=read_file("/sys/class/tty/tty0/active")
            if active and active!="tty1":
                return
            c=make_boot_splash(cols,rows)
            with open(marker,"w") as f:
                f.write("VaporwaveOS\n")
            self.output.present(c)
            time.sleep(3)
            self.output.invalidate()
        except Exception as e:
            print("[pearl-display] boot splash unavailable:",type(e).__name__,file=sys.stderr)

    def mirror_tick(self):
        # One inexpensive filesystem check while no remote viewer is open.
        if not os.path.exists(_MIRROR_REQUEST):
            return
        try:
            m=self.__dict__.get("_mirror")
            if m is None:
                m=load_module(os.path.join(os.path.dirname(os.path.abspath(__file__)),"pearl-screen-view.py"),"pearl_screen_view")
                self._mirror=m
            req=m.active_request()
            c=self.__dict__.get("_mirror_canvas")
            if not req or c is None:
                return
            now=time.monotonic()
            session=req["session"]
            if session==self.__dict__.get("_mirror_session") and now-self.__dict__.get("_mirror_at",0)<m.INTERVAL-.05:
                return
            cfg=self.d.conf_cached(30.0)
            secrets=m.secret_values(cfg,[self.stats.get("password")])
            screen=None
            if isinstance(self.output,Framebuffer):
                screen={"w":self.output.width,"h":self.output.height}
            data=m.encode(c.w,c.h,c.g,self.mode,matrix_color(cfg),secrets=secrets,screen=screen)
            m.write_json(m.FRAME,{"session":session,"at":time.time(),"data":data})
            self._mirror_session=session
            self._mirror_at=now
            current=m.active_request()
            if not current or current.get("session")!=session:
                m.cleanup(session)
        except Exception as e:
            # A mirror failure must never interrupt the physical display.
            if not self.__dict__.get("_mirror_warned"):
                print("[pearl-display] screen mirror:",type(e).__name__,file=sys.stderr)
                self._mirror_warned=True

    def close_mirror(self):
        self._mirror_canvas=None

    def draw(self,ping_cache=None):
        d=self.d
        self.open_output()
        now=time.monotonic()
        if not self.stats or now-self.last_stats>=5 or d._WAKE["v"]:
            self.collect()
            self.last_stats=now
            d._WAKE["v"]=False
        if isinstance(self.output,Framebuffer):
            cols,rows=self.output.cols,self.output.rows
        else:
            size=d.shutil.get_terminal_size((160,50))
            cols,rows=max(20,size.columns),max(12,size.lines)
        self.screens.resize(cols,rows)
        self.boot_splash(cols,rows)
        dt=min(1.0,max(0,now-self.last_frame))
        self.last_frame=now
        self.screens.step(dt)
        farm,stale=self.feed.snapshot()
        self.stats["time"]=time.time()
        color=matrix_color(d.conf_cached(30.0))
        if self.mode=="neon":
            c=Canvas(cols,rows,"#0a0014")
            theme=(d.conf_cached(30.0).get("THEME") or "VAPORWAVE").upper()
            if theme=="VAPORWAVE" and cols>=100 and rows>=50:
                self.screens.vapor_default(c,self.stats,rows-self.screens.strip_height())
                self.screens.alerts(c,self.stats,rows-self.screens.strip_height()-1)
            else:
                self.legacy_canvas(c,ping_cache if ping_cache is not None else {"v":None,"t":0})
            self.screens.farm(c,farm,stale,"#ff2bd6",self.stats.get("name",""))
        else:
            c=self.screens.render(self.mode,self.stats,farm,stale,color,now-self.started)
        try:
            self.output.present(c)
        except (OSError,ValueError) as e:
            if not isinstance(self.output,Framebuffer):raise
            print("[pearl-display] switching to terminal:",type(e).__name__,file=sys.stderr)
            self.close_output()
            self.fb_failed=True
        self._mirror_canvas=c
        self.mirror_tick()
        self.screens.frame+=1
        self.last_render=time.monotonic()

    def invalidate(self):
        if self.output is not None:self.output.invalidate()
        self.legacy=None

    def close_output(self):
        if self.output is not None:
            was_fb=isinstance(self.output,Framebuffer)
            self.output.close()
            self.output=None
            if was_fb:
                # Force the Linux console to redraw after framebuffer rendering.
                try:
                    sys.stdout.write(ESC+"[0;37;40m"+ESC+"[2J"+ESC+"[H")
                    sys.stdout.flush()
                    fcntl.ioctl(sys.stdout.fileno(),0x4B3A,0)  # KDSETMODE, KD_TEXT
                except Exception:
                    pass

    def close(self):
        self.close_output()
        self.feed.stop.set()
