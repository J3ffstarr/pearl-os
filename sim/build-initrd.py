#!/usr/bin/env python3
"""Append a tiny init-bottom hook + ORDER to initrd.img -> initrd-sim.img."""
import gzip, os, stat

SIM_DIR = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.join(SIM_DIR, "kernel", "initrd.img")
OUT = os.path.join(SIM_DIR, "kernel", "initrd-sim.img")

ORDER = b"""[ -x /scripts/init-bottom/udev ] && /scripts/init-bottom/udev "$@"
[ -x /scripts/init-bottom/99-pearl-sim ] && /scripts/init-bottom/99-pearl-sim "$@"
"""

HOOK = b"""#!/bin/sh
PREREQ=""
prereqs() { echo "$PREREQ"; }
case "$1" in prereqs) prereqs; exit 0;; esac
grep -q 'pearl_sim=1' /proc/cmdline || exit 0
echo "[initrd-sim] installing pearl-sim systemd units into ${rootmnt}" > /dev/console 2>&1 || true
mkdir -p "${rootmnt}/mnt/sim"
cat > "${rootmnt}/etc/systemd/system/pearl-sim-setup.service" <<'UNIT'
[Unit]
Description=PearlOS QEMU Simulator Setup
DefaultDependencies=no
After=local-fs.target
Before=NetworkManager.service systemd-resolved.service pearl-boot.service pearl-netwatch.service pearl-miner.service pearl-report.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/bash -c 'mkdir -p /mnt/sim && (mountpoint -q /mnt/sim || mount -t 9p -o trans=virtio,version=9p2000.L simshare /mnt/sim) && exec /mnt/sim/guest-setup.sh'
StandardOutput=journal+console
StandardError=journal+console
TimeoutStartSec=120

[Install]
WantedBy=sysinit.target
UNIT
cat > "${rootmnt}/etc/systemd/system/pearl-sim-runner.service" <<'UNIT'
[Unit]
Description=PearlOS QEMU Simulator Test Runner
After=multi-user.target pearl-boot.service NetworkManager.service pearl-netwatch.service pearl-miner.service pearl-report.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /mnt/sim/guest-runner.py
StandardOutput=journal+console
StandardError=journal+console
TimeoutStartSec=240

[Install]
WantedBy=multi-user.target
UNIT
mkdir -p "${rootmnt}/etc/systemd/system/sysinit.target.wants" "${rootmnt}/etc/systemd/system/multi-user.target.wants"
ln -sf /etc/systemd/system/pearl-sim-setup.service "${rootmnt}/etc/systemd/system/sysinit.target.wants/pearl-sim-setup.service"
ln -sf /etc/systemd/system/pearl-sim-runner.service "${rootmnt}/etc/systemd/system/multi-user.target.wants/pearl-sim-runner.service"
"""


def cpio_entry(name: bytes, data: bytes, mode: int, ino: int) -> bytes:
    namesize = len(name) + 1
    filesize = len(data)
    hdr = (
        f"070701{ino:08x}{mode:08x}{0:08x}{0:08x}{1:08x}{0:08x}"
        f"{filesize:08x}{0:08x}{0:08x}{0:08x}{0:08x}{namesize:08x}{0:08x}"
    ).encode()
    out = hdr + name + b"\x00"
    if len(out) % 4:
        out += b"\x00" * (4 - (len(out) % 4))
    out += data
    if len(out) % 4:
        out += b"\x00" * (4 - (len(out) % 4))
    return out


entries = b"".join([
    cpio_entry(b"scripts", b"", stat.S_IFDIR | 0o755, 1001),
    cpio_entry(b"scripts/init-bottom", b"", stat.S_IFDIR | 0o755, 1002),
    cpio_entry(b"scripts/init-bottom/ORDER", ORDER, stat.S_IFREG | 0o755, 1003),
    cpio_entry(b"scripts/init-bottom/99-pearl-sim", HOOK, stat.S_IFREG | 0o755, 1004),
    cpio_entry(b"TRAILER!!!", b"", 0, 0),
])

gz = gzip.compress(entries, compresslevel=9)
with open(BASE, "rb") as fin, open(OUT, "wb") as fout:
    fout.write(fin.read())
    fout.write(gz)
print(f"Wrote {OUT} ({os.path.getsize(OUT)} bytes)")
