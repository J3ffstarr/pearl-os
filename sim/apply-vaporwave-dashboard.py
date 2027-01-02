#!/usr/bin/env python3
"""Apply display controls and VaporwaveOS branding to the latest dashboard files."""
import argparse, ast, io, json, os, re, shutil, subprocess, tempfile
from pathlib import Path
from PIL import Image

ap=argparse.ArgumentParser()
ap.add_argument("--dashboard",default="/workspace/pearl-rigs-host")
ap.add_argument("--apply",action="store_true")
args=ap.parse_args()
root=Path(args.dashboard)
here=Path(__file__).resolve().parent

def brand(s):
    return re.sub(r'(?<![A-Za-z0-9_/\\.-])(PearlOS|PEARLOS|Pearl Rigs|PearlRigs)(?![A-Za-z0-9_/\\-])',
                  lambda m:"VAPORWAVEOS" if m.group()=="PEARLOS" else "VaporwaveOS",s)

with tempfile.TemporaryDirectory(prefix="vaporwave-dashboard-") as td:
 tmp=Path(td)
 copy=tmp/"dashboard"
 names=["server.py","static/app.js","static/features.js","static/pwa.js","static/index.html",
        "static/manifest.webmanifest","static/style.css"]
 original={n:(root/n).read_bytes() for n in names}
 for n,b in original.items():
  p=copy/n;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b)
 subprocess.run(["python3",str(here/"prepare-display-dashboard.py"),"--dashboard",str(copy),
                 "--output",str(tmp/"out"),"--apply"],check=True)
 data={n:(copy/n).read_text() for n in names}

 for n in ("static/app.js","static/features.js","static/pwa.js"):
  data[n]=brand(data[n])
 data["server.py"]="".join(
  brand(l) if any(k in l for k in ('"error"',"msg =","msg=","\"message\"")) and not l.lstrip().startswith("#") else l
  for l in data["server.py"].splitlines(True))

 def rep(n,a,b):
  if data[n].count(a)<1:raise SystemExit(f"{n}: missing branding anchor: {a}")
  data[n]=data[n].replace(a,b)

 rep("static/index.html",'content="PearlRigs"','content="VaporwaveOS"')
 rep("static/index.html","<title>Pearl Rigs</title>","<title>VaporwaveOS</title>")
 rep("static/index.html",'PEARL<span>//</span>RIGS','VAPORWAVE<span>OS</span>')
 manifest=json.loads(data["static/manifest.webmanifest"])
 manifest["name"]="VaporwaveOS";manifest["short_name"]="VaporwaveOS"
 data["static/manifest.webmanifest"]=json.dumps(manifest,indent=2)+"\n"
 rep("static/app.js",'''$("#app").innerHTML = earnings24Html() +''',
     '''$("#app").innerHTML = '<section class="vw-banner"><div class="vw-sun"></div><div class="vw-grid"></div><div class="vw-kicker">VAPORWAVEOS // MINING DASHBOARD</div><h2>VAPORWAVEOS</h2><p style="max-width:75%">Your mining farm &middot; Pearl (PRL) &amp; BCH</p></section>' + earnings24Html() +''')
 data["static/style.css"]+= (here/"vaporwave-dashboard.css").read_text()

 binary={n:v.encode() for n,v in data.items()}
 if (root/"linux_deferred.py").exists():
  raise SystemExit("live linux_deferred.py already exists; nothing applied")
 binary["linux_deferred.py"]=(here/"dashboard-linux-deferred.py").read_bytes()

 icon_path=here/"vaporwave-icon.png"
 icon=Image.open(icon_path).convert("RGBA")
 for name in ["icon-192.png","icon-512.png","icon-maskable-192.png","icon-maskable-512.png","apple-touch-icon.png"]:
  n="static/icons/"+name
  if not (root/n).exists():continue
  original[n]=(root/n).read_bytes()
  with Image.open(io.BytesIO(original[n])) as old:
   size=old.size
  if "maskable" in name or name=="apple-touch-icon.png":
   im=Image.new("RGBA",size,"#1b062b")
   inner=tuple(int(v*.76) for v in size)
   im.alpha_composite(icon.resize(inner,Image.Resampling.LANCZOS),((size[0]-inner[0])//2,(size[1]-inner[1])//2))
   if name=="apple-touch-icon.png":im=im.convert("RGB")
  else:
   im=icon.resize(size,Image.Resampling.LANCZOS)
  buf=io.BytesIO();im.save(buf,format="PNG");binary[n]=buf.getvalue()

 ast.parse(binary["server.py"].decode())
 ast.parse(binary["linux_deferred.py"].decode())
 for n in ("static/app.js","static/features.js","static/pwa.js"):
  p=tmp/Path(n).name;p.write_bytes(binary[n])
  if shutil.which("node"):subprocess.run(["node","--check",str(p)],check=True)

 state=root/"linux-deferred.json"
 if args.apply:
  for n,b in original.items():
   if (root/n).read_bytes()!=b:
    raise SystemExit(f"{n} changed while preparing; nothing applied")
  backup=root/"backups"/"pre-vaporwave"
  backup.mkdir(parents=True,exist_ok=True)
  for n in list(original)+["pushmode.py","push-rigs.json","devices.yaml","linux-deferred.json"]:
   src=root/n;dst=backup/n
   if src.exists() and not dst.exists():
    dst.parent.mkdir(parents=True,exist_ok=True)
    shutil.copy2(src,dst)
  backup.chmod(0o700)

  deferred=json.loads(state.read_text()) if state.exists() else {}
  rec=deferred.setdefault("3dbrick",{})
  rec["update"]="v2027.01.02-linux3"
  for k in ("update_at","update_attempts","update_cmd","error"):rec.pop(k,None)
  binary["linux-deferred.json"]=(json.dumps(deferred,indent=1)+"\n").encode()
  original.setdefault("linux-deferred.json",state.read_bytes() if state.exists() else b"")

  # Install the new module and persistent update first; server.py starts importing it last.
  order=["linux_deferred.py","linux-deferred.json"]+[n for n in binary if n not in ("linux_deferred.py","linux-deferred.json","server.py")]+["server.py"]
  written={}
  try:
   for n in order:
    p=root/n
    if n in original and original[n] and p.read_bytes()!=original[n]:
     raise RuntimeError(f"{n} changed before applying")
    if n=="linux_deferred.py" and p.exists():
     raise RuntimeError("linux_deferred.py appeared before applying")
    mode=0o600 if n=="linux-deferred.json" else ((p.stat().st_mode & 0o777) if p.exists() else 0o644)
    t=p.with_name(p.name+".vaporwave-new")
    t.write_bytes(binary[n]);os.chmod(t,mode);os.replace(t,p)
    written[n]=binary[n]
  except Exception:
   for n in reversed(list(written)):
    p=root/n
    if p.exists() and p.read_bytes()==written[n]:
     if n in original and original[n]:
      p.write_bytes(original[n])
     else:p.unlink()
   raise
  print("Dashboard updated. Backup:",backup)
 else:
  print("Dashboard changes validated:",", ".join(binary))
