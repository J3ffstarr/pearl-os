#!/usr/bin/env python3
"""Prepare (and optionally apply) dashboard display controls against the latest files."""
import argparse, ast, difflib, os
from pathlib import Path

ap=argparse.ArgumentParser()
ap.add_argument("--dashboard",default="/workspace/pearl-rigs-host")
ap.add_argument("--output",default="/workspace/pearl-screens/dashboard")
ap.add_argument("--apply",action="store_true")
args=ap.parse_args()
root=Path(args.dashboard);out=Path(args.output)
original={f:(root/f).read_text() for f in ("server.py","static/app.js")}
data=dict(original)

def replace(f,old,new,count=1):
 n=data[f].count(old)
 if n!=count:
  raise SystemExit(f"{f}: expected {count} occurrence(s), found {n}: {old[:100]}")
 data[f]=data[f].replace(old,new)

s="server.py";j="static/app.js"
replace(s,
"""        "display_mode": (str(raw.get("display_mode")).lower() if raw.get("display_mode") in ("neon", "matrix", "NEON", "MATRIX") else None),""",
"""        "display_mode": (str(raw.get("display_mode")).lower() if str(raw.get("display_mode") or "").lower() in ("neon", "matrix", "retro", "clock", "graph", "slideshow") else None),
        "matrix_color": (str(raw.get("matrix_color")).lower() if str(raw.get("matrix_color") or "").lower() in ("green", "red", "blue") else None),""")

validation='''        mode = str(body.get("mode") or "").strip().lower()
        if mode not in ("neon", "matrix"):
            return 400, {"ok": False, "error": "mode must be neon or matrix"}'''
newval='''        mode = str(body.get("mode") or "").strip().lower()
        color = str(body.get("matrix_color") or "").strip().lower()
        if "matrix_color" in body and color not in ("green", "red", "blue"):
            return 400, {"ok": False, "error": "matrix_color must be green, red or blue"}
        color_only = "mode" not in body and "matrix_color" in body
        if not color_only and mode not in ("neon", "matrix", "retro", "clock", "graph", "slideshow"):
            return 400, {"ok": False, "error": "mode must be neon, matrix, retro, clock, graph or slideshow"}
        if (color_only or "matrix_color" in body or mode not in ("neon", "matrix")) and dev.get("os") == "pearlos-windows":
            return 400, {"ok": False, "error": "new screen options are for PearlOS Linux"}
        display_payload = {}
        if not color_only:
            display_payload["mode"] = mode
        if "matrix_color" in body:
            display_payload["matrix_color"] = color'''
replace(s,validation,newval,2)
replace(s,newval+'\n        payload = {"mode": mode}',newval+'\n        payload = display_payload')
replace(s,'''        shared_patch = {"display_mode": payload["mode"]}''',
'''        shared_patch = {}
        if "mode" in payload:
            shared_patch["display_mode"] = payload["mode"]
        if "matrix_color" in payload:
            shared_patch["matrix_color"] = payload["matrix_color"]''')
replace(s,
'''            out["display_mode"] = payload["mode"]
            out["message"] = f"{dev['name']} display set to {payload['mode'].upper()}"
            with farm.lock:
                if dev["id"] in farm.state:
                    farm.state[dev["id"]]["display_mode"] = payload["mode"]''',
'''            changes = []
            with farm.lock:
                for key, field in (("mode", "display_mode"), ("matrix_color", "matrix_color")):
                    if key in payload:
                        out[field] = payload[key]
                        changes.append(payload[key].upper())
                        if dev["id"] in farm.state:
                            farm.state[dev["id"]][field] = payload[key]
            out["message"] = f"{dev['name']} display set to {' / '.join(changes)}"''')

a=data[s].index('    if action == "display":\n        if dev["type"] != "pearlos":')
b=data[s].index('    if farm.demo:',a+20)
direct=data[s][a:b]
direct=direct.replace('farm.demo_sim.display[dev["id"]] = mode','farm.demo_sim.display[dev["id"]] = mode or "matrix"')
direct=direct.replace('"POST", {"mode": mode},','"POST", display_payload,')
direct=direct.replace('''                    farm.state[dev["id"]]["display_mode"] = mode''',
'''                    if mode:
                        farm.state[dev["id"]]["display_mode"] = mode
                    if color:
                        farm.state[dev["id"]]["matrix_color"] = color''')
direct=direct.replace('''f"{dev['name']} display set to {mode.upper()}"''',
                      '''f"{dev['name']} display set to {(mode or color).upper()}"''')
data[s]=data[s][:a]+direct+data[s][b:]

replace(j,"function displayMode(d) {",
"""const displayModes = [["neon","NEON"],["matrix","MATRIX"],["retro","RETRO 8-BIT"],["clock","WALL CLOCK"],["graph","HASHRATE GRAPH"],["slideshow","SLIDESHOW"]];
function displayMode(d) {""")
replace(j,'return d.display_mode === "matrix" ? "matrix" : "neon";',
'return displayModes.some((m) => m[0] === d.display_mode) ? d.display_mode : "neon";')
a=data[j].index("function displayToggle(d, compact) {")
b=data[j].index("async function onDisplayClick(btn) {",a)
old=data[j][a:b]
ui='''function displayToggle(d, compact) {
  if (d.type !== "pearlos") return "";
  const mode = displayMode(d);
  const next = mode === "matrix" ? "neon" : "matrix";
  const known = d.demo || displayModes.some((m) => m[0] === d.display_mode);
  const label = next === "matrix" ? "MATRIX" : "NEON";
  const dis = !d.online || (!d.token_set && !d.demo);
  const deferred = (d.linux_deferred && d.linux_deferred.display) || {};
  const selectedMode = deferred.mode || mode;
  const selectedColor = deferred.matrix_color || d.matrix_color || "green";
  const deferLinux = !d.demo && !!d.push && (d.os === "pearlos-windows" || !!(d.linux_deferred && d.linux_deferred.update));
  const selectorDisabled = deferLinux ? !(d.token_set || d.linked) : dis;
  const selectors =
    '<select class="btn" style="min-height:40px;max-width:100%;flex:1 1 130px" data-display-select="' + esc(d.id) + '" data-display-field="mode" aria-label="Rig screen"' + (selectorDisabled ? " disabled" : "") + '>' +
      displayModes.map((m) => '<option value="' + m[0] + '"' + (m[0] === selectedMode ? " selected" : "") + '>' + m[1] + '</option>').join("") + '</select>' +
    '<select class="btn" style="min-height:40px;max-width:100%;flex:1 1 130px" data-display-select="' + esc(d.id) + '" data-display-field="matrix_color" aria-label="Matrix color"' + (selectorDisabled ? " disabled" : "") + '>' +
      [["green","GREEN"],["red","RED"],["blue","BLUE"]].map((m) => '<option value="' + m[0] + '"' + (selectedColor === m[0] ? " selected" : "") + '>Matrix ' + m[1] + '</option>').join("") + '</select>' +
    (deferLinux ? '<span class="note">Linux screens: changes apply after the rig boots PearlOS Linux and receives the screen update.</span>' : '');
  return '<div class="disp-toggle' + (compact ? " compact" : "") + '">' +
    (compact ? "" : '<span class="k">SCREEN ON THE RIG (tty1)</span>') +
    '<span class="disp-now">now: <b class="mode-' + mode + '">' + (known ? mode.toUpperCase() : "NEON?") + '</b></span>' +
    '<button type="button" class="btn disp-btn mode-' + next + '" data-display="' + esc(d.id) + '" data-mode="' + next + '"' + (dis ? " disabled" : "") +
      ' title="Switch the rig screen to ' + label + '">' + (next === "matrix" ? "&#x30C4; " : "&#9670; ") + label + '</button>' +
    selectors +
    (compact ? "" : '<span class="note">' + (known ? "Switches live, mining is not interrupted." : "Shows NEON until the rig reports its mode.") + '</span>') +
  '</div>';
}
'''
replace(j,old,ui)
replace(j,"\nconst pendingForce = {};",'''
document.addEventListener("change", async (e) => {
  const sel = e.target.closest && e.target.closest("[data-display-select]");
  if (!sel) return;
  e.stopPropagation();
  const id = sel.dataset.displaySelect, field = sel.dataset.displayField;
  const body = {};
  body[field] = sel.value;
  sel.disabled = true;
  try {
    const r = await api("/api/device/" + encodeURIComponent(id) + "/display", { method: "POST", body: body });
    if (r.ok && r.data.ok) {
      if (field === "mode") pendingDisplay[id] = sel.value;
      if (S.farm) S.farm.devices.forEach((x) => {
        if (x.id === id) x[field === "mode" ? "display_mode" : "matrix_color"] = sel.value;
      });
      toast(r.data.message || "Display updated");
    } else {
      toast("Display switch failed: " + (r.data.error || r.status), true);
    }
  } catch (err) {
    toast("Display switch failed: " + err.message, true);
  }
  sel.disabled = false;
  if (S.farm) {
    if (S.route && S.route.view === "detail") { $("#app").dataset.rig = ""; renderDetail(S.farm); }
    else if (!S.route || S.route.view === "home") renderHome(S.farm);
  }
});

const pendingForce = {};''')


# Include the same controls on each linked PearlOS home tile, outside its navigation link.
replace(j,
"""'</a>' + forceMiningControl(d, true) + '</div>';""",
"""'</a>' + (d.type === "pearlos" && (d.linked || d.token_set || d.demo) ? displayToggle(d, true) : "") + forceMiningControl(d, true) + '</div>';""")

# Keep an open selector from disappearing during automatic page refreshes.
replace(j,
"""      if ((S.route.view === "home" || S.route.view === "detail") && Date.now() < forcePressUntil) {""",
"""      if ((S.route.view === "home" || S.route.view === "detail") && (Date.now() < forcePressUntil || (document.activeElement && document.activeElement.matches && document.activeElement.matches("[data-display-select]")))) {""")
replace(j,
"""  if (pend && d.display_mode !== pend) return pend;""",
"""  if (pend && d.display_mode !== pend && !(d.os === "pearlos-windows")) return pend;""")

# Stop tile dropdown clicks from triggering parent navigation.
replace(j,"\nconst pendingForce = {};","""
document.addEventListener("click", (e) => {
  if (e.target.closest && e.target.closest("[data-display-select]")) e.stopPropagation();
});

const pendingForce = {};""")

# Persistent Linux-only delivery for dual-boot rigs.
deferred_name = "linux_deferred.py"
deferred_source = Path(__file__).with_name("dashboard-linux-deferred.py").read_text()
if (root / deferred_name).exists():
    raise SystemExit("linux_deferred.py already exists; refusing to overwrite it")

replace(s, "import pushmode as PUSH", "import pushmode as PUSH\nimport linux_deferred as LINUX_DEFERRED")
replace(s,
"""            rid = self._rig_auth()
            if not rid:
                return self._send(401, {"error": "invalid rig token"})
            cmds = self.farm.push.take(rid)""",
"""            rid = self._rig_auth()
            if not rid:
                return self._send(401, {"error": "invalid rig token"})
            auth_header = self.headers.get("Authorization", "")
            rig_token = auth_header[7:].strip() if auth_header.startswith("Bearer ") else self.headers.get("X-Rig-Token", "").strip()
            try:
                LINUX_DEFERRED.get(self.farm).deliver(self.farm, rid, rig_token)
            except Exception as e:
                import sys
                print("deferred Linux delivery:", type(e).__name__, file=sys.stderr)
            cmds = self.farm.push.take(rid)""")

replace(s,
"""        age = time.time() - rep["at"]
        base["last_report"] = rep["at"]""",
"""        if dev["type"] == "pearlos":
            deferred = LINUX_DEFERRED.get(self).view(dev["id"])
            if deferred["update"] or deferred["display"] or deferred["error"]:
                base["linux_deferred"] = deferred
        age = time.time() - rep["at"]
        base["last_report"] = rep["at"]""")

replace(s,
"""        payload = display_payload
    elif action == "fan":""",
"""        payload = display_payload
        rep = hub.report(dev["id"]) or {}
        raw = rep.get("raw") or {}
        deferred_hub = LINUX_DEFERRED.get(farm)
        deferred = deferred_hub.view(dev["id"])
        windows = str(raw.get("os") or "").lower() in ("pearlos-windows", "windows", "win")
        if deferred["update"] or (windows and ("matrix_color" in payload or payload.get("mode") not in ("neon", "matrix"))):
            deferred_hub.set_display(dev["id"], payload)
            out = {"ok": True, "queued": True, "message": f"{dev['name']}: screen saved for PearlOS Linux"}
            if "mode" in payload:
                out["display_mode"] = payload["mode"]
            if "matrix_color" in payload:
                out["matrix_color"] = payload["matrix_color"]
            return 202, out
        deferred_hub.clear_display(dev["id"], payload)
    elif action == "fan":""")

# Dual-boot Windows can save a choice for the next Linux boot.
first = data[s].index("def push_control")
last = data[s].index("def control(")
segment = data[s][first:last]
condition = """        if (color_only or "matrix_color" in body or mode not in ("neon", "matrix")) and dev.get("os") == "pearlos-windows":"""
assert segment.count(condition) == 1
segment = segment.replace(condition, condition[:-1] + """ and not LINUX_DEFERRED.get(farm).view(dev["id"])["update"] and not (hub.data.get("rigs", {}).get(dev["id"]) or {}).get("token_sha256"):""")
data[s] = data[s][:first] + segment + data[s][last:]

replace(j,
"""      if (field === "mode") pendingDisplay[id] = sel.value;
      if (S.farm) S.farm.devices.forEach((x) => {
        if (x.id === id) x[field === "mode" ? "display_mode" : "matrix_color"] = sel.value;
      });""",
"""      if (S.farm) S.farm.devices.forEach((x) => {
        if (x.id !== id) return;
        if (r.status === 202 && String(r.data.message || "").includes("screen saved for")) {
          x.linux_deferred = x.linux_deferred || { display: {} };
          x.linux_deferred.display = Object.assign({}, x.linux_deferred.display || {}, body);
          delete pendingDisplay[id];
        } else {
          if (field === "mode") pendingDisplay[id] = sel.value;
          x[field === "mode" ? "display_mode" : "matrix_color"] = sel.value;
        }
      });""")
replace(j, "  sel.disabled = false;\n  if (S.farm) {", "  sel.disabled = false;\n  sel.blur();\n  if (S.farm) {")

replace(s,
"""            st, resp = http_json(f"http://{dev['ip']}:{dev['port']}/api/display", "POST", {"mode": mode},
                                 {"Authorization": "Bearer " + dev["token"]}, timeout=10)
        except (URLError, OSError, socket.timeout) as e:
            return 502, {"ok": False, "error": f"could not reach device: {getattr(e, 'reason', e)}"}
        ok = 200 <= st < 300
        msg = None
        if st in (404, 405):
            msg = "this rig's PearlOS does not have the Matrix display update yet (run the pearl-update one-liner over SSH)"
        elif st == 401:
            msg = "rig rejected the control token"
        elif st == 403:
            msg = "control API disabled on the rig (set CONTROL_TOKEN in its pearl.conf)"
        if ok:
            with farm.lock:
                if dev["id"] in farm.state:
                    farm.state[dev["id"]]["display_mode"] = mode
        return (200 if ok else 502), {"ok": ok, "status": st, "display_mode": mode if ok else None, "response": resp,""",
"""            st, resp = http_json(f"http://{dev['ip']}:{dev['port']}/api/display", "POST", display_payload,
                                 {"Authorization": "Bearer " + dev["token"]}, timeout=10)
        except (URLError, OSError, socket.timeout) as e:
            return 502, {"ok": False, "error": f"could not reach device: {getattr(e, 'reason', e)}"}
        ok = 200 <= st < 300
        msg = None
        if st in (404, 405):
            msg = "this rig's PearlOS does not have the Matrix display update yet (run the pearl-update one-liner over SSH)"
        elif st == 401:
            msg = "rig rejected the control token"
        elif st == 403:
            msg = "control API disabled on the rig (set CONTROL_TOKEN in its pearl.conf)"
        if ok:
            with farm.lock:
                if dev["id"] in farm.state:
                    for key, field in (("mode", "display_mode"), ("matrix_color", "matrix_color")):
                        if key in display_payload:
                            farm.state[dev["id"]][field] = display_payload[key]
        mode = mode or ("matrix " + color)
        return (200 if ok else 502), {"ok": ok, "status": st, "display_mode": mode if ok else None, "response": resp,""")

ast.parse(data[s])
diff=""
(out / deferred_name).parent.mkdir(parents=True, exist_ok=True)
(out / deferred_name).write_text(deferred_source)
for f in data:
 p=out/f;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(data[f])
 diff+="".join(difflib.unified_diff(original[f].splitlines(True),data[f].splitlines(True),fromfile="a/"+f,tofile="b/"+f))
(out/"display-controls.patch").write_text(diff)
if args.apply:
 backup = root / "backups" / "pre-vaporwave"
 backup.mkdir(parents=True, exist_ok=True)
 for f in ("server.py", "static/app.js", "static/style.css", "pushmode.py", "push-rigs.json"):
  src = root / f
  if src.exists():
   dst = backup / f
   dst.parent.mkdir(parents=True, exist_ok=True)
   if not dst.exists():
    import shutil
    shutil.copy2(src, dst)
 for f in data:
  if (root/f).read_text()!=original[f]:
   raise SystemExit(f"{f} changed while preparing; nothing applied")
 module_path = root / deferred_name
 if module_path.exists():
  raise SystemExit("linux_deferred.py appeared while preparing")
 module_path.write_text(deferred_source)
 for f in data:
  p=root/f
  tmp=p.with_name(p.name+".display-new")
  tmp.write_text(data[f]);os.chmod(tmp,p.stat().st_mode)
  if p.read_text()!=original[f]:
   tmp.unlink()
   raise SystemExit(f"{f} changed before applying")
  os.replace(tmp,p)
 print("Dashboard patch applied; restart is required for server changes.")
else:
 print("Prepared",out/"display-controls.patch")
