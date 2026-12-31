#!/bin/bash
# PearlOS remote installer for a running HiveOS rig.
# Usage:
#   curl -fsSL <release>/install-to-disk.sh -o install-to-disk.sh
#   sudo bash install-to-disk.sh --list
#   sudo bash install-to-disk.sh --target /dev/sdX [--conf /path/pearl.conf] [--yes]
# Downloads the release image parts, verifies sha256, writes the image to the target disk,
# optionally writes a config (e.g. the private 3DBRICK config) to the PEARLOS partition,
# and sets a one-time UEFI BootNext entry for the target disk.
set -euo pipefail

REPO="J3ffstarr/pearl-os"
TAG="__TAG__"
BASE="https://github.com/$REPO/releases/download/$TAG"
TARGET=""; CONF=""; YES=0; LIST=0; LOCAL_DIR=""

while [ $# -gt 0 ]; do
  case "$1" in
    --target) TARGET="$2"; shift 2 ;;
    --conf) CONF="$2"; shift 2 ;;
    --yes) YES=1; shift ;;
    --list) LIST=1; shift ;;
    --from-dir) LOCAL_DIR="$2"; shift 2 ;;
    *) echo "unknown option: $1"; exit 1 ;;
  esac
done

[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }

root_disk() {
  local src pk
  src=$(findmnt -n -o SOURCE / || true)
  pk=$(lsblk -no PKNAME "$src" 2>/dev/null | head -1 || true)
  if [ -n "$pk" ]; then echo "/dev/$pk"; else echo "$src"; fi
}

if [ $LIST = 1 ]; then
  echo "Disks:"; lsblk -d -o NAME,SIZE,MODEL,TRAN,TYPE | grep -v loop || true
  echo "Current root disk: $(root_disk)"
  exit 0
fi

[ -n "$TARGET" ] || { echo "missing --target /dev/sdX (see --list)"; exit 1; }
[ -b "$TARGET" ] || { echo "$TARGET is not a block device"; exit 1; }
RD=$(root_disk)
if [ "$(readlink -f "$TARGET")" = "$(readlink -f "$RD")" ]; then
  echo "REFUSING: $TARGET is the disk the running system booted from ($RD). Choose another USB stick."
  exit 1
fi
if lsblk -ln -o MOUNTPOINT "$TARGET" | grep -q '[^[:space:]]'; then
  echo "REFUSING: $TARGET or one of its partitions is mounted. Unmount it first."
  exit 1
fi

echo "Target disk: $TARGET"
lsblk -d -o NAME,SIZE,MODEL,TRAN "$TARGET"
echo "This ERASES everything on $TARGET."
if [ $YES != 1 ]; then
  read -r -p "Type YES to continue: " ans
  [ "$ans" = YES ] || { echo "aborted"; exit 1; }
fi

WORK=$(mktemp -d /tmp/pearlos-install.XXXX)
cd "$WORK"

if [ -n "$LOCAL_DIR" ]; then
  cp "$LOCAL_DIR"/pearlos-*.img.xz.part* "$LOCAL_DIR"/SHA256SUMS . 2>/dev/null || true
else
  curl -fsSL "$BASE/SHA256SUMS" -o SHA256SUMS
  for f in $(awk '{print $2}' SHA256SUMS | grep '\.part' | sed 's/^\*//'); do
    echo "downloading $f"
    curl -fL --retry 3 "$BASE/$f" -o "$f"
  done
fi
[ -f SHA256SUMS ] || { echo "SHA256SUMS missing"; exit 1; }
sha256sum -c SHA256SUMS || { echo "CHECKSUM MISMATCH - aborting"; exit 1; }

IMGXZ=$(awk '{print $2}' SHA256SUMS | sed 's/^\*//' | grep '\.part' | head -1 | sed 's/\.part.*//')
echo "writing image to $TARGET ..."
cat "$IMGXZ".part* | xz -dc | dd of="$TARGET" bs=4M conv=fsync status=progress
sync
partprobe "$TARGET" 2>/dev/null || blockdev --rereadpt "$TARGET" 2>/dev/null || true
sleep 2

PART=""
for p in "$TARGET"?*; do
  [ -b "$p" ] || continue
  if [ "$(blkid -s LABEL -o value "$p" 2>/dev/null)" = PEARLOS ]; then PART="$p"; fi
done

if [ -n "$CONF" ]; then
  [ -f "$CONF" ] || { echo "config $CONF not found"; exit 1; }
  [ -n "$PART" ] || { echo "PEARLOS partition not found"; exit 1; }
  mkdir -p /mnt/pearlos-cfg
  mount "$PART" /mnt/pearlos-cfg
  cp "$CONF" /mnt/pearlos-cfg/pearl.conf
  sync; umount /mnt/pearlos-cfg
  echo "wrote $CONF to $PART as pearl.conf"
fi

if [ -d /sys/firmware/efi ] && command -v efibootmgr >/dev/null; then
  NUM=""
  if [ -n "$PART" ]; then
    PNUM=$(echo "$PART" | sed "s|^$TARGET||; s|^p||")
    efibootmgr -c -d "$TARGET" -p "$PNUM" -L "PearlOS" -l '\EFI\BOOT\BOOTX64.EFI' >/dev/null || true
    NUM=$(efibootmgr | awk '/PearlOS/ {print substr($1,5,4); exit}')
  fi
  if [ -n "$NUM" ]; then
    efibootmgr -n "$NUM" >/dev/null && echo "Next boot (once) will use PearlOS on $TARGET (BootNext $NUM)."
  else
    echo "Could not create UEFI boot entry. Pick the USB in the boot menu."
  fi
else
  echo "Not booted in UEFI mode or efibootmgr missing. Pick the USB in the boot menu."
fi

cd /; rm -rf "$WORK"
echo "Done. Reboot to start PearlOS. The random SSH password is shown on the monitor (tty1)."
