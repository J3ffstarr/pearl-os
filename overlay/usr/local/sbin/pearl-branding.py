#!/usr/bin/env python3
"""Apply visible VaporwaveOS branding without changing boot identifiers or boot order."""
import os, re, shutil, sys
from pathlib import Path

def atomic(path, data, mode=None):
    path=Path(path)
    tmp=path.with_name(path.name+".vaporwave-new")
    if mode is None:
        mode=(path.stat().st_mode & 0o777) if path.exists() else 0o644
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,mode)
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if tmp.exists():
            tmp.unlink()

def rebrand_grub(text):
    out=[]
    for line in text.splitlines(True):
        m=re.match(r"""^(\s*(?:menuentry|submenu)\s+)(['"])(.*?)\2(.*)$""",line,re.S)
        if m:
            title=m.group(3)
            title=re.sub(r"^(Advanced options for )?PearlOS(?=$|[ ,])",
                         lambda x:(x.group(1) or "")+"VaporwaveOS",title)
            line=m.group(1)+m.group(2)+title+m.group(2)+m.group(4)
        out.append(line)
    return "".join(out)

def update_file(path, transform, check=False):
    path=Path(path)
    if not path.is_file() or path.is_symlink():
        return
    old=path.read_bytes()
    try:
        new=transform(old.decode("utf-8")).encode("utf-8")
    except UnicodeDecodeError:
        return
    if old==new:
        return
    if check and shutil.which("grub-script-check"):
        import tempfile
        with tempfile.NamedTemporaryFile() as f:
            f.write(new);f.flush()
            subprocess.run(["grub-script-check",f.name],check=True,capture_output=True,timeout=10)
    backup_dir=Path("/var/lib/pearlos/pre-vaporwave")
    backup_dir.mkdir(parents=True,exist_ok=True)
    backup=backup_dir/str(path).strip("/").replace("/","_")
    if not backup.exists():
        shutil.copy2(path,backup)
    atomic(path,new)

import subprocess

def main():
    motd=Path("/etc/profile.d/vaporwave-motd.txt")
    if motd.is_file():
        content=motd.read_text(encoding="utf-8")
        try:
            update_file("/etc/motd",lambda _:content)
            if not Path("/etc/motd").exists():
                atomic("/etc/motd",content.encode("utf-8"),0o644)
        except Exception as e:
            print("[pearl-branding] MOTD:",type(e).__name__,str(e),file=sys.stderr)
    for name in ("/boot/efi/grub.cfg","/boot/grub/grub.cfg"):
        try:
            if name=="/boot/efi/grub.cfg" and not os.path.ismount("/boot/efi"):
                continue
            update_file(name,rebrand_grub,check=True)
        except Exception as e:
            print("[pearl-branding] boot menu:",type(e).__name__,str(e),file=sys.stderr)
    try:
        update_file("/etc/default/grub",lambda s:s.replace('GRUB_DISTRIBUTOR="PearlOS"','GRUB_DISTRIBUTOR="VaporwaveOS"'))
    except Exception as e:
        print("[pearl-branding] GRUB default:",type(e).__name__,str(e),file=sys.stderr)

if __name__=="__main__":
    main()
