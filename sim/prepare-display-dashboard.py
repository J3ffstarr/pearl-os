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
  const advanced = d.demo || d.os !== "pearlos-windows";
  const selectors = !compact && advanced ?
    '<select class="btn" data-display-select="' + esc(d.id) + '" data-display-field="mode" aria-label="Rig screen"'+ (dis ? " disabled" : "") + '>' +
      displayModes.map((m) => '<option value="' + m[0] + '"' + (m[0] === mode ? " selected" : "") + '>' + m[1] + '</option>').join("") + '</select>' +
    '<select class="btn" data-display-select="' + esc(d.id) + '" data-display-field="matrix_color" aria-label="Matrix color"' + (dis ? " disabled" : "") + '>' +
      [["green","GREEN"],["red","RED"],["blue","BLUE"]].map((m) => '<option value="' + m[0] + '"' + ((d.matrix_color || "green") === m[0] ? " selected" : "") + '>Matrix ' + m[1] + '</option>').join("") + '</select>' : "";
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

ast.parse(data[s])
diff=""
for f in data:
 p=out/f;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(data[f])
 diff+="".join(difflib.unified_diff(original[f].splitlines(True),data[f].splitlines(True),fromfile="a/"+f,tofile="b/"+f))
(out/"display-controls.patch").write_text(diff)
if args.apply:
 for f in data:
  if (root/f).read_text()!=original[f]:
   raise SystemExit(f"{f} changed while preparing; nothing applied")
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
