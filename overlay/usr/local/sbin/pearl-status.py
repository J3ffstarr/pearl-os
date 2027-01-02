#!/usr/bin/env python3
"""Tiny local status page for PearlOS. Reads SRBMiner API + nvidia-smi."""
import json, os, subprocess, time, html, socket
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.request import urlopen

def sh(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""

def conf():
    path = os.environ.get("PEARL_CONF_PATH") or sh(["/usr/local/sbin/pearl-config-path"], 5).strip() or "/etc/pearl/pearl.conf"
    d = {}
    try:
        for line in open(path, encoding="utf-8", errors="replace"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return d, path

def miner():
    try:
        with urlopen("http://127.0.0.1:21550", timeout=4) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None

def _bus(b):
    b = (b or "").strip().lower()
    parts = b.split(":")
    return ":".join(parts[-2:]) if len(parts) >= 2 else b

def smi():
    out = sh(["nvidia-smi", "--query-gpu=index,name,temperature.gpu,fan.speed,power.draw,power.limit,clocks.gr,clocks.mem,utilization.gpu,pci.bus_id",
              "--format=csv,noheader,nounits"])
    gpus = []
    for line in out.strip().splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) >= 9:
            g = dict(zip(["index", "name", "temp", "fan", "power", "plimit", "core", "mem", "util"], p))
            if len(p) >= 10:
                g["bus"] = _bus(p[9])
            gpus.append(g)
    # Memory-junction temperature and fan/memory readings come from pearl-fan's NVML status.
    try:
        fans = {int(f.get("index")): f for f in (fan_status().get("gpus") or []) if isinstance(f, dict) and f.get("index") is not None}
    except Exception:
        fans = {}
    for g in gpus:
        try:
            f = fans.get(int(g["index"]))
        except Exception:
            f = None
        if f and f.get("mem_temp") is not None:
            g["mem_temp"] = f.get("mem_temp")
    return gpus

def uptime():
    try:
        s = float(open("/proc/uptime").read().split()[0])
    except Exception:
        return "?"
    d, r = divmod(int(s), 86400); h, r = divmod(r, 3600); m = r // 60
    return f"{d}d {h}h {m}m"

def fmt_hash(h):
    try:
        h = float(h)
    except Exception:
        return "-"
    for unit in ["H/s", "KH/s", "MH/s", "GH/s", "TH/s", "PH/s"]:
        if h < 1000:
            return f"{h:.2f} {unit}"
        h /= 1000
    return f"{h:.2f} EH/s"

def network():
    info = {"ethernet": [], "wifi": [], "last_wifi": ""}
    try:
        info["last_wifi"] = open("/var/lib/pearlos/last-wifi").read().strip()
    except Exception:
        pass
    out = sh(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"], 8)
    for line in out.strip().splitlines():
        p = line.split(":")
        if len(p) < 4:
            continue
        dev, typ, state, con = p[0], p[1], p[2], ":".join(p[3:])
        ip = ""
        if state.startswith("connected"):
            ip = sh(["nmcli", "-g", "IP4.ADDRESS", "device", "show", dev], 5).strip().split("\n")[0]
        if typ == "ethernet":
            info["ethernet"].append({"device": dev, "state": state, "ip": ip})
        elif typ == "wifi":
            ssid, signal = "", ""
            if state == "connected":
                w = sh(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL", "device", "wifi", "list", "ifname", dev, "--rescan", "no"], 8)
                for wl in w.splitlines():
                    if wl.startswith("*"):
                        parts = wl.split(":")
                        ssid = ":".join(parts[1:-1]); signal = parts[-1]
            info["wifi"].append({"device": dev, "state": state, "ssid": ssid, "signal": signal, "ip": ip})
    return info

def short_wallet(w):
    w = w or ""
    if len(w) <= 14:
        return w
    return w[:8] + "..." + w[-6:]

def wallet_alert():
    return os.path.exists("/var/lib/pearlos/wallet-alert")

def collect():
    c, path = conf()
    m = miner()
    gpus = smi()
    algos, per_gpu = [], {}
    if m:
        for a in m.get("algorithms", []) or []:
            hr = a.get("hashrate", {}) or {}
            sh_ = a.get("shares", {}) or {}
            pool = a.get("pool")
            if isinstance(pool, dict):
                pool = pool.get("pool")
            algos.append({"name": a.get("name"), "pool": pool,
                          "now": hr.get("now"), "1min": hr.get("1min"), "1hr": hr.get("1hr"),
                          "accepted": sh_.get("accepted"), "rejected": sh_.get("rejected")})
            for k, v in (hr.get("gpu", {}) or {}).items():
                if k.startswith("gpu"):
                    try:
                        per_gpu[int(k[3:])] = v
                    except Exception:
                        pass
    active = sh(["systemctl", "is-active", "pearl-miner"], 5).strip() or "?"
    drv = sh(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"], 5).split("\n")[0].strip()
    return {"hostname": socket.gethostname(), "ips": sh(["hostname", "-I"], 5).split(), "uptime": uptime(),
            "miner_service": active, "miner_api": m is not None, "miner_version": (m or {}).get("miner_version"),
            "mining_time": (m or {}).get("mining_time"), "algorithms": algos, "gpus": gpus, "per_gpu_hash": per_gpu,
            "driver": drv, "network": network(), "theme": (c.get("THEME") or "VAPORWAVE").upper(), "config_path": path, "pool": c.get("POOL"), "worker": c.get("WORKER_NAME") or socket.gethostname(),
            "wallet": short_wallet(c.get("WALLET")), "wallet_changed": wallet_alert(), "time": time.strftime("%Y-%m-%d %H:%M:%S %Z")}

def netline(d):
    e = html.escape
    n = d.get("network") or {}
    parts = []
    for x in n.get("ethernet", []):
        parts.append(f"Ethernet {e(x['device'])}: {e(x['state'])}" + (f" ({e(x['ip'])})" if x['ip'] else ""))
    for x in n.get("wifi", []):
        s = f"Wi-Fi {e(x['device'])}: {e(x['state'])}"
        if x.get("ssid"):
            s += f" - {e(x['ssid'])}"
        if x.get("signal"):
            s += f" signal {e(x['signal'])}%"
        if x.get("ip"):
            s += f" ({e(x['ip'])})"
        parts.append(s)
    if not n.get("wifi"):
        parts.append("Wi-Fi: no adapter detected")
    if n.get("last_wifi"):
        parts.append(f"last Wi-Fi: {e(n['last_wifi'])}")
    return " | ".join(parts) or "no network info"

THEMES = {
    "VAPORWAVE":  dict(bg="#07000f", panel="#120322", primary="#ff2bd6", secondary="#9d4edd", accent="#00f0ff", good="#39ff14", warn="#ffe600", bad="#ff3860", text="#ece6ff"),
    "CYBERGREEN": dict(bg="#000800", panel="#02140a", primary="#39ff14", secondary="#00c853", accent="#00f0ff", good="#39ff14", warn="#ffe600", bad="#ff3860", text="#d6ffd6"),
    "AMBER":      dict(bg="#0a0500", panel="#1a0e00", primary="#ffb000", secondary="#ff7b00", accent="#ffd580", good="#ffcc33", warn="#ff8800", bad="#ff3860", text="#ffe0a3"),
}

def temp_color(t):
    try:
        v = float(t)
    except Exception:
        return "#888"
    if v >= 80: return "var(--bad)"
    if v >= 70: return "var(--warn)"
    return "var(--good)"

def page(d):
    e = html.escape
    c, _ = conf()
    theme = (c.get("THEME") or "VAPORWAVE").upper()
    T = THEMES.get(theme, THEMES["VAPORWAVE"])
    total = 0.0; acc = 0; rej = 0
    for a in d["algorithms"]:
        try: total += float(a["1min"] or a["now"] or 0)
        except Exception: pass
        try: acc += int(a["accepted"] or 0); rej += int(a["rejected"] or 0)
        except Exception: pass
    connected = d["miner_api"] and total > 0
    rows, power = "", 0.0
    for g in d["gpus"]:
        try: power += float(g["power"])
        except Exception: pass
        h = d["per_gpu_hash"].get(int(g["index"])) if g["index"].isdigit() else None
        try: tp = max(0, min(100, float(g["temp"])))
        except Exception: tp = 0
        rows += (f"<tr><td>{e(g['index'])}</td><td>{e(g['name'])}</td><td class='hr'>{fmt_hash(h) if h is not None else '-'}</td>"
                 f"<td style='color:{temp_color(g['temp'])}'>{e(g['temp'])} C<div class='bar'><i style='width:{tp}%;background:{temp_color(g['temp'])}'></i></div></td>"
                 f"<td>{e(g['fan'])}%</td><td>{e(g['power'])} / {e(g['plimit'])} W</td>"
                 f"<td>{e(g['core'])}</td><td>{e(g['mem'])}</td><td>{e(g['util'])}%</td></tr>")
    arows = "".join(f"<tr><td>{e(str(a['name']))}</td><td>{e(str(a['pool']))}</td><td>{fmt_hash(a['now'])}</td><td>{fmt_hash(a['1min'])}</td>"
                    f"<td>{fmt_hash(a['1hr'])}</td><td>{e(str(a['accepted']))}</td><td>{e(str(a['rejected']))}</td></tr>" for a in d["algorithms"])
    if connected:
        badge = "<span class='badge ok'><i></i>POOL: CONNECTED</span>"
    elif d["miner_api"]:
        badge = "<span class='badge warn'><i></i>POOL: CONNECTED? / NO HASHRATE</span>"
    else:
        badge = "<span class='badge bad'><i></i>POOL: DISCONNECTED / RECONNECTING</span>"
    vars_ = ";".join(f"--{k}:{v}" for k, v in T.items())
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="10">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(d['hostname'])} - VaporwaveOS</title>
<style>
:root{{{vars_}}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--text);font-family:"Courier New",ui-monospace,Menlo,Consolas,monospace;overflow-x:hidden}}
canvas#rain{{position:fixed;inset:0;z-index:0;opacity:.28;pointer-events:none}}
main{{position:relative;z-index:1;max-width:1200px;margin:0 auto;padding:18px}}
.panel{{background:linear-gradient(180deg,var(--panel),rgba(0,0,0,.55));border:1px solid var(--primary);border-radius:10px;padding:14px 18px;margin:14px 0;
 box-shadow:0 0 8px var(--primary),0 0 22px color-mix(in srgb,var(--secondary) 60%,transparent),inset 0 0 18px rgba(255,255,255,.03);animation:glow 4s ease-in-out infinite}}
@keyframes glow{{0%,100%{{box-shadow:0 0 6px var(--primary),0 0 18px var(--secondary)}}50%{{box-shadow:0 0 14px var(--primary),0 0 34px var(--secondary)}}}}
h1{{margin:0;font-size:1.9em;letter-spacing:.12em;color:var(--primary);text-shadow:0 0 6px var(--primary),0 0 18px var(--secondary),2px 2px 0 var(--accent)}}
h1 small{{color:var(--accent);font-size:.5em;letter-spacing:.3em}}
h3{{color:var(--accent);letter-spacing:.15em;margin:.4em 0;text-shadow:0 0 8px var(--accent)}}
.big{{font-size:2.6em;color:var(--primary);text-shadow:0 0 10px var(--primary),0 0 24px var(--secondary);font-weight:bold}}
.muted{{opacity:.75}}
.badge{{display:inline-block;padding:6px 14px;border-radius:999px;font-weight:bold;letter-spacing:.12em;border:1px solid currentColor}}
.badge i{{display:inline-block;width:.7em;height:.7em;border-radius:50%;background:currentColor;margin-right:.6em;box-shadow:0 0 10px currentColor}}
.badge.ok{{color:var(--good);animation:pulse 1.6s ease-in-out infinite}}
.badge.warn{{color:var(--warn);animation:pulse 1.2s ease-in-out infinite}}
.badge.bad{{color:var(--bad);animation:pulse .8s ease-in-out infinite}}
@keyframes pulse{{0%,100%{{box-shadow:0 0 4px currentColor;opacity:.85}}50%{{box-shadow:0 0 18px currentColor,0 0 36px currentColor;opacity:1}}}}
table{{border-collapse:collapse;width:100%;margin:6px 0}}
td,th{{border-bottom:1px solid color-mix(in srgb,var(--secondary) 60%,transparent);padding:6px 10px;text-align:left}}
th{{color:var(--accent);font-weight:normal;letter-spacing:.1em}}
td.hr{{color:var(--primary);font-weight:bold}}
.bar{{height:5px;background:rgba(255,255,255,.08);border-radius:3px;margin-top:3px;overflow:hidden}}
.bar i{{display:block;height:100%;box-shadow:0 0 6px currentColor;transition:width .8s}}
svg.spark{{width:100%;height:70px;display:block}}
svg.spark polyline{{fill:none;stroke:var(--accent);stroke-width:2;filter:drop-shadow(0 0 4px var(--accent));stroke-dasharray:1200;animation:draw 2.5s linear infinite}}
@keyframes draw{{from{{stroke-dashoffset:1200}}to{{stroke-dashoffset:0}}}}
a{{color:var(--accent)}}
.alert{{background:#3a0010;border-color:var(--bad);color:#fff;font-weight:bold;font-size:1.3em;text-align:center;animation:pulse .8s infinite}}
.grid{{display:flex;flex-wrap:wrap;gap:14px}}.grid .panel{{flex:1 1 260px}}
</style></head><body>
<canvas id="rain"></canvas>
<main>
{"<div class='panel alert'>&#9888; WALLET CHANGED - check WALLET in pearl.conf. If you did not change it, stop the rig and investigate.</div>" if d.get("wallet_changed") else ""}
<div class="panel"><h1>VAPORWAVEOS <small>// {e(theme)}</small></h1>
<div class="muted">wallet {e(str(d.get("wallet") or ""))}</div><div class="muted">rig <b style="color:var(--accent)">{e(str(d['worker']))}</b> &nbsp; host {e(d['hostname'])} &nbsp; uptime {d['uptime']} &nbsp; {e(d['time'])}</div></div>
<div class="grid">
 <div class="panel"><div class="muted">TOTAL HASHRATE</div><div class="big">{fmt_hash(total)}</div><div class="muted">{power:.0f} W GPU total</div>
  <svg class="spark" viewBox="0 0 300 70" preserveAspectRatio="none"><polyline id="spark" points=""/></svg></div>
 <div class="panel"><div class="muted">POOL</div><p>{badge}</p><div>{e(str(d['pool']))}</div>
  <div class="muted">shares <span style="color:var(--good)">{acc} accepted</span> / <span style="color:var(--bad)">{rej} rejected</span></div>
  <div class="muted">miner service: {e(d['miner_service'])} | SRBMiner {e(str(d['miner_version']))}</div></div>
 <div class="panel"><div class="muted">NETWORK</div><p>{netline(d)}</p><div class="muted">IP: {e(', '.join(d['ips']))}</div><div class="muted">NVIDIA driver: {e(d['driver'])}</div></div>
</div>
<div class="panel"><h3>GPUs</h3><table><tr><th>#</th><th>GPU</th><th>Hashrate</th><th>Temp</th><th>Fan</th><th>Power / limit</th><th>Core MHz</th><th>Mem MHz</th><th>Util</th></tr>{rows or '<tr><td colspan=9>no NVIDIA GPUs detected</td></tr>'}</table></div>
<div class="panel"><h3>ALGORITHMS</h3><table><tr><th>Algo</th><th>Pool</th><th>Now</th><th>1 min</th><th>1 hr</th><th>Accepted</th><th>Rejected</th></tr>{arows or '<tr><td colspan=7>no data</td></tr>'}</table></div>
<p class="muted"><small>Config: {e(d['config_path'])} | JSON: <a href="/api">/api</a> | theme: THEME=VAPORWAVE / CYBERGREEN / AMBER in pearl.conf</small></p>
</main>
<script>
(function(){{
 var total={total};
 try{{var h=JSON.parse(localStorage.getItem('pearlHist')||'[]');h.push(total);if(h.length>60)h=h.slice(-60);localStorage.setItem('pearlHist',JSON.stringify(h));
  var mx=Math.max.apply(null,h.concat([1]));var pts=h.map(function(v,i){{return (i*300/Math.max(1,h.length-1)).toFixed(1)+','+(66-(v/mx)*60).toFixed(1)}}).join(' ');
  document.getElementById('spark').setAttribute('points',pts);}}catch(e){{}}
 var cv=document.getElementById('rain'),cx=cv.getContext('2d');
 function size(){{cv.width=innerWidth;cv.height=innerHeight}} size(); addEventListener('resize',size);
 var chars='01ﾊﾐﾋｳｼﾅﾓﾆｻﾜﾂｵﾘｱﾎﾃﾏｹﾒｴｶｷﾑﾕﾗｾﾈｽﾀﾇﾍ<>/\\|';
 var cols=Math.floor(innerWidth/16), drops=Array(cols).fill(0).map(function(){{return Math.random()*-50}});
 var col=getComputedStyle(document.documentElement).getPropertyValue('--accent');
 setInterval(function(){{
  cx.fillStyle='rgba(0,0,0,0.08)';cx.fillRect(0,0,cv.width,cv.height);
  cx.fillStyle=col;cx.font='14px monospace';
  for(var i=0;i<drops.length;i++){{cx.fillText(chars[Math.floor(Math.random()*chars.length)],i*16,drops[i]*16);if(drops[i]*16>cv.height&&Math.random()>0.975)drops[i]=0;drops[i]++;}}
 }},90);
}})();
</script>
</body></html>"""


import importlib.util as _ilu

def _load_safety():
    for cand in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "pearl-safety.py"),
                 "/usr/local/sbin/pearl-safety.py"):
        if os.path.exists(cand):
            spec = _ilu.spec_from_file_location("pearl_safety", cand)
            mod = _ilu.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    return None

SAFETY = _load_safety()

def _load_miner_ver():
    for cand in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "pearl-miner-version.py"),
                 "/usr/local/sbin/pearl-miner-version.py"):
        if os.path.exists(cand):
            spec = _ilu.spec_from_file_location("pearl_miner_ver", cand)
            mod = _ilu.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    return None

MINER_VER = _load_miner_ver()

OC_KEYS = {"power_limit": "POWER_LIMIT", "core_offset": "CORE_OFFSET", "mem_offset": "MEM_OFFSET",
           "lock_core_clock": "LOCK_CORE_CLOCK", "lock_mem_clock": "LOCK_MEM_CLOCK", "fan": "FAN"}

def gpu_count():
    out = sh(["nvidia-smi", "-L"], 8)
    return len([l for l in out.splitlines() if l.startswith("GPU ")])

def read_list(c, key, n):
    v = c.get(key, "")
    if not v:
        return [""] * n
    parts = [x.strip() for x in v.split(",")]
    if len(parts) == 1:
        return parts * n
    return (parts + [""] * n)[:n]

def write_conf_keys(path, updates):
    try:
        lines = open(path, encoding="utf-8", errors="replace").read().replace("\r\n", "\n").split("\n")
    except Exception:
        lines = []
    done = set()
    for i, line in enumerate(lines):
        st = line.strip()
        if st.startswith("#") or "=" not in st:
            continue
        k = st.split("=", 1)[0].strip()
        if k in updates:
            lines[i] = f"{k}={updates[k]}"
            done.add(k)
    for k, v in updates.items():
        if k not in done:
            lines.append(f"{k}={v}")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).rstrip("\n") + "\n")
    os.replace(tmp, path)

def apply_oc(body):
    c, path = conf()
    n = max(gpu_count(), 1)
    gpus = body.get("gpus")
    if gpus is None and isinstance(body.get("fan_curve"), list):
        gpus = []
    if not isinstance(gpus, list) or (not gpus and not isinstance(body.get("fan_curve"), list)):
        return 400, {"error": "expected JSON {\"gpus\": [{\"index\": 0, ...}]}"}
    lim = SAFETY.hard_limits(c) if SAFETY else {}
    clamped = []
    eff_c = dict(c)
    if SAFETY:
        eff_c.update({k: v for k, v in SAFETY.effective_oc(c).items() if v != ""})
    updates = {}
    lists = {k: read_list(eff_c, v, n) for k, v in OC_KEYS.items()}
    results = []
    for g in gpus:
        try:
            i = int(g.get("index"))
        except Exception:
            return 400, {"error": "each gpu needs an integer index"}
        if i < 0 or i >= n:
            return 400, {"error": f"gpu index {i} out of range (0..{n-1})"}
        for field, key in OC_KEYS.items():
            if field not in g or g[field] is None:
                continue
            try:
                val = int(g[field])
            except Exception:
                return 400, {"error": f"{field} must be an integer"}
            if field in ("power_limit", "lock_core_clock", "lock_mem_clock", "fan") and val < 0:
                return 400, {"error": f"{field} must be >= 0"}
            if field == "fan" and val > 100:
                return 400, {"error": "fan must be 0..100"}
            if field in ("core_offset", "mem_offset") and not -1000 <= val <= 1000:
                return 400, {"error": f"{field} out of range"}
            if SAFETY:
                val, warn = SAFETY.clamp_oc_value(field, val, i, lim)
                if warn:
                    clamped.append(warn)
            lists[field][i] = str(val)
            if field == "power_limit" and val > 0:
                r = subprocess.run(["nvidia-smi", "-i", str(i), "-pl", str(val)], capture_output=True, text=True)
                results.append({"gpu": i, "power_limit": val, "ok": r.returncode == 0})
            if field == "lock_core_clock" and val > 0:
                r = subprocess.run(["nvidia-smi", "-i", str(i), "-lgc", str(val)], capture_output=True, text=True)
                results.append({"gpu": i, "lock_core_clock": val, "ok": r.returncode == 0})
            elif field == "lock_core_clock" and val == 0:
                r = subprocess.run(["nvidia-smi", "-i", str(i), "-rgc"], capture_output=True, text=True)
                results.append({"gpu": i, "lock_core_clock": 0, "ok": r.returncode == 0})
            if field == "lock_mem_clock" and val > 0:
                r = subprocess.run(["nvidia-smi", "-i", str(i), "-lmc", str(val)], capture_output=True, text=True)
                results.append({"gpu": i, "lock_mem_clock": val, "ok": r.returncode == 0})
            elif field == "lock_mem_clock" and val == 0:
                r = subprocess.run(["nvidia-smi", "-i", str(i), "-rmc"], capture_output=True, text=True)
                results.append({"gpu": i, "lock_mem_clock": 0, "ok": r.returncode == 0})
    for field, key in OC_KEYS.items():
        if any(field in g for g in gpus if isinstance(g, dict)):
            updates[key] = ",".join(lists[field])
    if "FAN_CURVE" and isinstance(body.get("fan_curve"), list):
        curve = []
        for pt in body["fan_curve"]:
            try:
                t, f = int(pt[0]), int(pt[1])
            except Exception:
                return 400, {"error": "fan_curve must be [[temp, fan%], ...]"}
            if not (0 <= f <= 100 and 0 <= t <= 120):
                return 400, {"error": "fan_curve values out of range"}
            curve.append(f"{t}:{f}")
        updates["FAN_CURVE"] = ",".join(curve)
    # Fan settings go to the runtime file read by pearl-fan (no pearl.conf write, no miner restart).
    fan_changed = {}
    if "FAN_CURVE" in updates:
        fan_changed["curve"] = [[int(x.split(":")[0]), int(x.split(":")[1])] for x in updates.pop("FAN_CURVE").split(",")]
    if "FAN" in updates:
        try:
            fan_changed["manual"] = [int(x) if x.strip() else 0 for x in updates.pop("FAN").split(",")]
            fan_changed["mode"] = "manual"
        except Exception:
            pass
    if fan_changed and SAFETY:
        fan_changed, fw = SAFETY.clamp_fan_settings(fan_changed, lim)
        clamped.extend(fw)
    if SAFETY:
        SAFETY.start_probation("api/oc", pending_oc=updates or None, pending_fan=fan_changed or None)
    if fan_changed:
        rt = fan_runtime()
        rt.update(fan_changed)
        try:
            os.makedirs(os.path.dirname(FAN_RUNTIME_FILE), exist_ok=True)
            tmp = FAN_RUNTIME_FILE + ".tmp"
            with open(tmp, "w") as f:
                json.dump(rt, f)
            os.chmod(tmp, 0o644)
            os.replace(tmp, FAN_RUNTIME_FILE)
        except Exception as e:
            return 500, {"error": f"could not save fan settings: {e}"}
    miner_restarted = False
    if updates:
        updates["PROFILE"] = "manual"
        try:
            if SAFETY:
                oc_rt = SAFETY._read_json(SAFETY.OC_RUNTIME_FILE, {})
                oc_rt.update(updates)
                SAFETY._write_json_atomic(SAFETY.OC_RUNTIME_FILE, oc_rt)
            else:
                write_conf_keys(path, updates)
        except Exception as e:
            return 500, {"error": f"could not save OC settings: {e}"}
        subprocess.run(["systemctl", "restart", "pearl-miner"], capture_output=True)
        miner_restarted = True
    saved = dict(updates)
    saved.update({"fan_" + k: v for k, v in fan_changed.items()})
    return 200, {"ok": True, "saved": saved, "applied": results, "config": path,
                 "miner_restarted": miner_restarted, "clamped": clamped,
                 "probation": (SAFETY.status_view().get("probation") if SAFETY else None)}

# ---------------- per-GPU auto-tune (pearl-tune) ----------------
def _tune_mod():
    for cand in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "pearl-tune"),
                 "/usr/local/sbin/pearl-tune"):
        if os.path.exists(cand):
            from importlib.machinery import SourceFileLoader
            spec = _ilu.spec_from_loader("pearl_tune", SourceFileLoader("pearl_tune", cand))
            mod = _ilu.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    return None

def tune_view():
    try:
        mod = _tune_mod()
        if not mod:
            return {"available": False}
        st = mod.status()
        s = st.get("status") or {}
        return {"available": True, "running": st.get("running"), "message": s.get("message"),
                "started": s.get("started"), "finished": s.get("finished"), "ok": s.get("ok"),
                "profiles": st.get("profiles"), "can_revert": st.get("can_revert"),
                "results": {b: {k: r.get(k) for k in ("ok", "reason", "settings", "before")}
                             for b, r in (s.get("results") or {}).items() if isinstance(r, dict)}}
    except Exception as e:
        return {"available": False, "error": type(e).__name__}

def tune_action(body):
    mod = _tune_mod()
    if not mod:
        return 404, {"error": "pearl-tune is not installed on this rig"}
    action = str(body.get("action") or "start").strip().lower()
    if action == "start":
        if mod.tune_running():
            return 409, {"error": "a tuning run is already active"}
        args = ["/usr/local/sbin/pearl-tune", "start"]
        gpu = str(body.get("gpu") or "").strip().lower()
        if gpu:
            if not all(ch in "0123456789abcdef:." for ch in gpu) or len(gpu) > 16:
                return 400, {"error": "gpu must be an index or PCI bus id"}
            args += ["--gpu", gpu]
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return 200, {"ok": True, "message": "auto-tune started"}
    if action in ("stop", "revert"):
        r = subprocess.run(["/usr/local/sbin/pearl-tune", action], capture_output=True, text=True, timeout=120)
        return 200, {"ok": r.returncode == 0, "message": (r.stdout or r.stderr).strip()}
    return 400, {"error": "action must be start, stop or revert"}

def stats_view(d):
    total = 0.0
    for a in d.get("algorithms", []):
        try:
            total += float(a["1min"] or a["now"] or 0)
        except Exception:
            pass
    gpus = []
    for g in d.get("gpus", []):
        gg = dict(g)
        try:
            gg["hashrate"] = d.get("per_gpu_hash", {}).get(int(g["index"]))
        except Exception:
            gg["hashrate"] = None
        gpus.append(gg)
    pool_status = "connected" if (d.get("miner_api") and total > 0) else ("no_hashrate" if d.get("miner_api") else "miner_not_responding")
    return {"rig": d.get("worker"), "hostname": d.get("hostname"), "uptime": d.get("uptime"),
            "total_hashrate": total, "algorithms": d.get("algorithms"), "pool": d.get("pool"), "pool_status": pool_status,
            "miner_service": d.get("miner_service"), "gpus": gpus, "network": d.get("network"),
            "wallet": d.get("wallet"), "wallet_changed": d.get("wallet_changed"), "time": d.get("time"),
            "display_mode": display_mode(), "matrix_color": matrix_color(), "pearlos_version": pearlos_version(), "boot_check": boot_check(), "signed_updates": True, "tune": tune_view(), "safety": (SAFETY.status_view() if SAFETY else None), "active_sheet": (MINER_VER.active_sheet() if MINER_VER else None), "miner_versions": (MINER_VER.version_state() if MINER_VER else None), **fan_view()}

# ---------------- display mode (neon | matrix) ----------------
DISPLAY_MODE_FILE = "/var/lib/pearlos/display-mode"
DISPLAY_MODES = ("neon", "matrix", "retro", "clock", "graph", "slideshow")
PEARLOS_VERSION_FILE = "/etc/pearl/version"

def display_mode():
    try:
        with open(DISPLAY_MODE_FILE) as f:
            m = f.read(32).strip().lower()
        if m in DISPLAY_MODES:
            return m
    except Exception:
        pass
    c, _ = conf()
    m = (c.get("DISPLAY_MODE") or "slideshow").strip().lower()
    return m if m in DISPLAY_MODES else "slideshow"

def set_display_mode(mode):
    mode = str(mode or "").strip().lower()
    if mode not in DISPLAY_MODES:
        return 400, {"error": "mode must be neon, matrix, retro, clock, graph or slideshow"}
    try:
        os.makedirs(os.path.dirname(DISPLAY_MODE_FILE), exist_ok=True)
        tmp = DISPLAY_MODE_FILE + ".tmp"
        with open(tmp, "w") as f:
            f.write(mode + "\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, DISPLAY_MODE_FILE)
    except Exception as e:
        return 500, {"error": f"could not save display mode: {e}"}
    # nudge the display (it also re-reads the file every frame / 0.25 s)
    subprocess.run(["systemctl", "kill", "-s", "HUP", "pearl-display.service"], capture_output=True)
    return 200, {"ok": True, "display_mode": mode, "miner_restarted": False}

MATRIX_COLOR_FILE = "/var/lib/pearlos/matrix-color"
MATRIX_COLORS = ("green", "red", "blue")

def matrix_color():
    try:
        with open(MATRIX_COLOR_FILE) as f:
            color = f.read(32).strip().lower()
        if color in MATRIX_COLORS:
            return color
    except OSError:
        pass
    c, _ = conf()
    color = (c.get("MATRIX_COLOR") or "green").strip().lower()
    return color if color in MATRIX_COLORS else "green"

def set_display(body):
    # Validate everything before writing either setting. Do not rewrite pearl.conf:
    # changing that file restarts the miner.
    if "mode" not in body and "matrix_color" not in body:
        return 400, {"error": "mode or matrix_color required"}
    mode = str(body.get("mode") or "").strip().lower() if "mode" in body else None
    color = str(body.get("matrix_color") or "").strip().lower() if "matrix_color" in body else None
    if mode is not None and mode not in DISPLAY_MODES:
        return 400, {"error": "mode must be " + ", ".join(DISPLAY_MODES)}
    if color is not None and color not in MATRIX_COLORS:
        return 400, {"error": "matrix_color must be green, red or blue"}
    if color is not None:
        try:
            os.makedirs(os.path.dirname(MATRIX_COLOR_FILE), exist_ok=True)
            tmp = MATRIX_COLOR_FILE + ".tmp"
            with open(tmp, "w") as f:
                f.write(color + "\n")
            os.chmod(tmp, 0o644)
            os.replace(tmp, MATRIX_COLOR_FILE)
        except OSError as e:
            return 500, {"error": f"could not save matrix color: {e}"}
    if mode is not None:
        status, result = set_display_mode(mode)
    else:
        subprocess.run(["systemctl", "kill", "-s", "HUP", "pearl-display.service"], capture_output=True)
        status, result = 200, {"ok": True, "display_mode": display_mode(), "miner_restarted": False}
    if status == 200:
        result["matrix_color"] = matrix_color()
    return status, result


def boot_check():
    try:
        import json as _json
        return _json.load(open("/run/pearl/boot-check.json"))
    except Exception:
        return None

def pearlos_version():
    try:
        return open(PEARLOS_VERSION_FILE).read().strip()
    except Exception:
        return "unknown"

UPDATE_STATE = {"running": False, "started": None, "result": None}

def start_update(tag=None):
    if not os.path.exists("/usr/local/sbin/pearl-update"):
        return 501, {"error": "pearl-update is not installed on this rig yet; run the SSH one-liner once"}
    if UPDATE_STATE["running"]:
        return 409, {"error": "an update is already running"}
    cmd = ["/usr/local/sbin/pearl-update"]
    if tag:
        tag = str(tag)
        import re
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", tag):
            return 400, {"error": "bad tag"}
        cmd.append(tag)
    # detached so restarting pearl-status does not kill the update
    logf = open("/var/log/pearl/update.log", "a")
    subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    UPDATE_STATE.update(running=True, started=time.time())
    return 202, {"ok": True, "message": "update started; see /var/log/pearl/update.log", "version": pearlos_version()}

# ---------------- fan control (pearl-fan service) ----------------
FAN_RUNTIME_FILE = "/var/lib/pearlos/fan-control.json"
FAN_STATUS_FILE = "/run/pearl/fan-status.json"
FAN_DEFAULT_CURVE = "40:40,55:55,65:75,72:90,78:100"
FAN_MODES = ("auto", "manual", "default")

def _fan_curve_points(curve):
    if isinstance(curve, str):
        pts = []
        for it in [x for x in curve.replace(";", ",").split(",") if x.strip()]:
            if ":" not in it:
                raise ValueError("curve points must be temp:fan")
            a, b = it.split(":", 1)
            pts.append([float(a), float(b)])
    elif isinstance(curve, list):
        pts = []
        for it in curve:
            if not isinstance(it, (list, tuple)) or len(it) != 2:
                raise ValueError("curve points must be [temp, fan]")
            pts.append([float(it[0]), float(it[1])])
    else:
        raise ValueError("bad curve")
    if not (2 <= len(pts) <= 10):
        raise ValueError("curve needs 2-10 points")
    for t, f in pts:
        if not (0 <= t <= 120 and 0 <= f <= 100):
            raise ValueError("curve temps must be 0-120 and fan 0-100")
    pts.sort()
    for a, b in zip(pts, pts[1:]):
        if a[0] == b[0]:
            raise ValueError("curve temps must be different")
    return [[int(round(t)), int(round(f))] for t, f in pts]

def fan_runtime():
    try:
        with open(FAN_RUNTIME_FILE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}

def fan_settings():
    c, _ = conf()
    rt = fan_runtime()
    mode = str(rt.get("mode") or c.get("FAN_MODE") or "auto").strip().lower()
    if mode not in FAN_MODES:
        mode = "auto"
    try:
        curve = _fan_curve_points(rt.get("curve") or c.get("FAN_CURVE") or FAN_DEFAULT_CURVE)
    except Exception:
        curve = _fan_curve_points(FAN_DEFAULT_CURVE)
    def fnum_(v, d):
        try:
            return float(v)
        except Exception:
            return d
    fan_min = fnum_(rt.get("min") if rt.get("min") is not None else c.get("FAN_MIN"), 40)
    crit = fnum_(rt.get("crit") if rt.get("crit") is not None else c.get("FAN_CRIT_TEMP"), 80)
    return mode, curve, fan_min, crit

def fan_status():
    try:
        with open(FAN_STATUS_FILE) as f:
            d = json.load(f)
        d["stale"] = time.time() - float(d.get("time", 0)) > 30
        return d
    except Exception:
        return {"failsafe": None, "stale": True, "gpus": [], "reason": "pearl-fan status not available"}

def fan_view():
    mode, curve, fan_min, crit = fan_settings()
    st = fan_status()
    svc = sh(["systemctl", "is-active", "pearl-fan"], 4).strip() or "unknown"
    failsafe = bool(st.get("failsafe")) or st.get("stale") or svc not in ("active", "unknown")
    reason = st.get("reason") or ""
    if st.get("stale") and not reason:
        reason = "pearl-fan is not reporting (fans should be at 100%)"
    elif svc not in ("active", "unknown") and not reason:
        reason = f"pearl-fan service is {svc}"
    return {"fan_mode": mode, "fan_curve": curve, "fan_min": fan_min, "fan_crit_temp": crit,
            "fan_service": svc, "fan_failsafe": failsafe, "fan_failsafe_reason": reason,
            "fan_method": st.get("method"),
            "fans": [{"index": g.get("index"), "target": g.get("target"), "actual": g.get("actual"),
                      "temp": g.get("temp"), "mem_temp": g.get("mem_temp"), "emergency": g.get("emergency")}
                     for g in st.get("gpus", []) if isinstance(g, dict)]}

def set_fan(body):
    rt = fan_runtime()
    changed = {}
    if "mode" in body and body["mode"] is not None:
        m = str(body["mode"]).strip().lower()
        if m not in FAN_MODES:
            return 400, {"error": "mode must be auto, manual or default"}
        rt["mode"] = m; changed["mode"] = m
    if "curve" in body and body["curve"] is not None:
        try:
            pts = _fan_curve_points(body["curve"])
        except Exception as e:
            return 400, {"error": f"bad curve: {e}"}
        rt["curve"] = pts; changed["curve"] = pts
    for key, lo, hi in (("min", 0, 100), ("crit", 50, 100)):
        if key in body and body[key] is not None:
            try:
                v = float(body[key])
            except Exception:
                return 400, {"error": f"{key} must be a number"}
            if not (lo <= v <= hi):
                return 400, {"error": f"{key} must be {lo}..{hi}"}
            rt[key] = int(round(v)); changed[key] = rt[key]
    if "manual" in body and isinstance(body["manual"], list):
        try:
            rt["manual"] = [max(0, min(100, int(x))) for x in body["manual"]]
            changed["manual"] = rt["manual"]
        except Exception:
            return 400, {"error": "manual must be a list of fan percentages"}
    if not changed:
        return 400, {"error": "nothing to change (mode, curve, min, crit)"}
    clamped = []
    if SAFETY:
        c_, _ = conf()
        lim = SAFETY.hard_limits(c_)
        changed, clamped = SAFETY.clamp_fan_settings(changed, lim)
        rt.update(changed)
        SAFETY.start_probation("api/fan", pending_fan=changed)
    try:
        os.makedirs(os.path.dirname(FAN_RUNTIME_FILE), exist_ok=True)
        tmp = FAN_RUNTIME_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(rt, f)
        os.chmod(tmp, 0o644)
        os.replace(tmp, FAN_RUNTIME_FILE)
    except Exception as e:
        return 500, {"error": f"could not save fan settings: {e}"}
    mode, curve, fan_min, crit = fan_settings()
    return 200, {"ok": True, "saved": changed, "fan_mode": mode, "fan_curve": curve, "fan_min": fan_min,
                 "fan_crit_temp": crit, "miner_restarted": False, "clamped": clamped,
                 "probation": (SAFETY.status_view().get("probation") if SAFETY else None),
                 "note": "pearl-fan applies changes within a few seconds"}

class H(BaseHTTPRequestHandler):
    def _authed(self):
        c, _ = conf()
        pw = c.get("STATUS_PASSWORD", "")
        if not pw:
            return True
        import base64
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                user, _, p = base64.b64decode(h[6:]).decode("utf-8", "replace").partition(":")
                import hmac
                return hmac.compare_digest(p, pw)
            except Exception:
                return False
        return False

    def _deny(self):
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="PearlOS"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _readonly(self):
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_PUT = do_DELETE = do_PATCH = _readonly

    def _json(self, code, obj):
        body = json.dumps(obj, indent=1).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def _control_ok(self):
        import hmac
        c, _ = conf()
        tok = c.get("CONTROL_TOKEN", "")
        if not tok:
            return False, 403, "control API disabled (set CONTROL_TOKEN in pearl.conf)"
        h = self.headers.get("Authorization", "")
        given = h[7:] if h.startswith("Bearer ") else self.headers.get("X-Control-Token", "")
        if not hmac.compare_digest(given, tok):
            return False, 401, "invalid control token"
        return True, 200, ""

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/")
        if path not in ("/api/oc", "/api/miner/restart", "/api/miner/start", "/api/miner/stop", "/api/os/switch", "/api/display", "/api/update", "/api/fan", "/api/safety/ack", "/api/safety/revert", "/api/sheet", "/api/miner/version", "/api/tune", "/api/screen-stream"):
            return self._readonly()
        ok, code, msg = self._control_ok()
        if not ok:
            return self._json(code, {"error": msg})
        if path == "/api/screen-stream":
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                if n < 0 or n > 4096:
                    raise ValueError()
                body = json.loads(self.rfile.read(n).decode() or "{}")
                if not isinstance(body, dict):
                    raise ValueError()
                from importlib.machinery import SourceFileLoader
                m = SourceFileLoader("pearl_screen_view_status", os.path.join(os.path.dirname(os.path.abspath(__file__)), "pearl-screen-view.py")).load_module()
                code, res = m.control(body)
                return self._json(code, res)
            except (ValueError, UnicodeError):
                return self._json(400, {"error": "invalid JSON"})
            except OSError:
                return self._json(500, {"error": "screen mirror unavailable"})
        if path == "/api/safety/ack":
            rev = SAFETY.ack_revert() if SAFETY else None
            return self._json(200, {"ok": True, "last_revert": rev})
        if path == "/api/sheet":
            if not MINER_VER:
                return self._json(500, {"error": "sheet manager not installed"})
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                body = json.loads(self.rfile.read(min(n, 65536)).decode() or "{}")
            except Exception:
                return self._json(400, {"error": "invalid JSON"})
            try:
                res = MINER_VER.apply_sheet(body)
                if isinstance(body.get("oc"), dict) and body["oc"]:
                    oc_code, oc_res = apply_oc(body["oc"])
                    res["oc_result"] = oc_res
                return self._json(200, res)
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except Exception as e:
                return self._json(500, {"error": str(e)})
        if path == "/api/miner/version":
            if not MINER_VER:
                return self._json(500, {"error": "miner version manager not installed"})
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                body = json.loads(self.rfile.read(min(n, 65536)).decode() or "{}")
            except Exception:
                return self._json(400, {"error": "invalid JSON"})
            try:
                if body.get("action") == "revert":
                    res = MINER_VER.revert_version()
                    return self._json(200 if res.get("ok") else 400, res)
                ver = body.get("version")
                if not ver:
                    return self._json(400, {"error": "version is required"})
                res = MINER_VER.switch_version(ver, url_override=body.get("url_override"), skip_download=bool(body.get("skip_download")))
                return self._json(200, res)
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except Exception as e:
                return self._json(500, {"error": str(e)})
        if path == "/api/safety/revert":
            rev = SAFETY.revert_to_lkg("manual revert via API") if SAFETY else None
            return self._json(200, {"ok": True, "last_revert": rev})
        if path in ("/api/display", "/api/update", "/api/fan", "/api/tune"):
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(min(n, 65536)).decode() if n else ""
                body = json.loads(raw) if raw.strip() else {}
                if not isinstance(body, dict):
                    raise ValueError
            except Exception:
                return self._json(400, {"error": "invalid JSON"})
            if path == "/api/display":
                code, res = set_display(body)
            elif path == "/api/fan":
                code, res = set_fan(body)
            elif path == "/api/tune":
                code, res = tune_action(body)
            else:
                code, res = start_update(body.get("tag"))
            return self._json(code, res)
        if path == "/api/miner/restart":
            r = subprocess.run(["systemctl", "restart", "pearl-miner"], capture_output=True, text=True)
            return self._json(200 if r.returncode == 0 else 500, {"ok": r.returncode == 0})
        if path == "/api/miner/start":
            r = subprocess.run(["systemctl", "start", "pearl-miner"], capture_output=True, text=True)
            return self._json(200 if r.returncode == 0 else 500, {"ok": r.returncode == 0, "message": "miner started" if r.returncode == 0 else (r.stderr or "start failed")})
        if path == "/api/miner/stop":
            r = subprocess.run(["systemctl", "stop", "pearl-miner"], capture_output=True, text=True)
            return self._json(200 if r.returncode == 0 else 500, {"ok": r.returncode == 0, "message": "miner stopped" if r.returncode == 0 else (r.stderr or "stop failed")})
        if path == "/api/os/switch":
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                body = json.loads(self.rfile.read(min(n, 65536)).decode() or "{}") if n else {}
            except Exception:
                body = {}
            target = str(body.get("target") or "pearlos-windows").strip().lower()
            r = subprocess.run(["/usr/local/sbin/pearl-os-switch.sh", target], capture_output=True, text=True, timeout=20)
            if r.returncode == 0:
                return self._json(200, {"ok": True, "message": (r.stdout.strip() or "Rebooting into Windows")})
            return self._json(500, {"ok": False, "error": (r.stderr.strip() or r.stdout.strip() or "OS switch failed")})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(min(n, 65536)).decode() or "{}")
        except Exception:
            return self._json(400, {"error": "invalid JSON"})
        code, res = apply_oc(body)
        return self._json(code, res)

    def do_HEAD(self):
        if not self._authed():
            return self._deny()
        self.send_response(200); self.end_headers()

    def do_GET(self):
        if not self._authed():
            return self._deny()
        d = collect()
        p_clean = self.path.split("?")[0].rstrip("/")
        if p_clean == "/api/miner/versions":
            d = MINER_VER.version_state() if MINER_VER else {"installed": [], "active": None}
            body = json.dumps(d, indent=1).encode(); ct = "application/json"
            self.send_response(200); self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            return
        if p_clean == "/api/stats":
            d = stats_view(d)
            body = json.dumps(d, indent=1).encode(); ct = "application/json"
        elif self.path.startswith("/api"):
            body = json.dumps(d, indent=1).encode(); ct = "application/json"
        else:
            body = page(d).encode(); ct = "text/html; charset=utf-8"
        self.send_response(200); self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a):
        pass

if __name__ == "__main__":
    c, _ = conf()
    port = int(os.environ.get("PEARL_WEB_PORT") or c.get("WEB_PORT") or 8080)
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
