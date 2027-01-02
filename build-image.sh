#!/bin/bash
# Build a flashable PearlOS USB image (Ubuntu 24.04 base, BIOS + UEFI boot).
# Output: /workspace/pearl-os/pearlos-<date>.img  (+ .xz)
# Needs root (sudo), loop devices, and internet.
set -eo pipefail
MNT=/var/tmp/pearlos-build/mnt
export PATH=/usr/local/sbin:/usr/sbin:/sbin:$PATH
SRC="$(cd "$(dirname "$0")" && pwd)"
SIZE_GB="${SIZE_GB:-10}"
OUT="${OUT:-$SRC/pearlos-$(date +%Y%m%d)-wifi.img}"
WORK=/var/tmp/pearlos-build
BASE_URL=https://cloud-images.ubuntu.com/releases/24.04/release/ubuntu-24.04-server-cloudimg-amd64-root.tar.xz

[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
mkdir -p "$SRC/cache" "$WORK"
cd "$SRC/cache"
[ -f ubuntu-24.04-server-cloudimg-amd64-root.tar.xz ] || curl -fSL -o ubuntu-24.04-server-cloudimg-amd64-root.tar.xz "$BASE_URL"
[ -f SRBMiner-Multi-4-0-1-Linux.tar.gz ] || cp "$SRC/research/SRBMiner-Multi-4-0-1-Linux.tar.gz" . 2>/dev/null || \
  curl -fSL -o SRBMiner-Multi-4-0-1-Linux.tar.gz https://github.com/doktor83/SRBMiner-Multi/releases/download/4.0.1/SRBMiner-Multi-4-0-1-Linux.tar.gz

rm -rf "$WORK/rootfs"; mkdir -p "$WORK/rootfs"
tar xJf ubuntu-24.04-server-cloudimg-amd64-root.tar.xz -C "$WORK/rootfs"
ROOT="$WORK/rootfs"

# cloud-init would reset users/hostname; disable it
touch "$ROOT/etc/cloud/cloud-init.disabled"
rm -f "$ROOT/etc/netplan/"*.yaml
cat > "$ROOT/etc/netplan/01-pearl-dhcp.yaml" <<'EOF'
network:
  version: 2
  ethernets:
    all-en:
      match: {name: "en*"}
      dhcp4: true
    all-eth:
      match: {name: "eth*"}
      dhcp4: true
EOF
chmod 600 "$ROOT/etc/netplan/01-pearl-dhcp.yaml"
echo pearlos > "$ROOT/etc/hostname"

"$SRC/install.sh" --rootfs "$ROOT"

# image
rm -f "$OUT"
truncate -s "${SIZE_GB}G" "$OUT"
parted -s "$OUT" mklabel gpt
parted -s "$OUT" mkpart bios_grub 1MiB 2MiB
parted -s "$OUT" set 1 bios_grub on
parted -s "$OUT" mkpart PEARLOS fat32 2MiB 514MiB
parted -s "$OUT" set 2 esp on
parted -s "$OUT" mkpart rootfs ext4 514MiB 100%

LOOP=$(losetup -f --show "$OUT")
partx -a "$LOOP" || ls "${LOOP}p3"
sleep 1
cleanup() { umount -lf "$MNT/boot/efi" 2>/dev/null || true; umount -lf "$MNT" 2>/dev/null || true; partx -d "$LOOP" 2>/dev/null || true; losetup -d "$LOOP" 2>/dev/null || true; }
trap cleanup EXIT
mkfs.fat -F 32 -n PEARLOS "${LOOP}p2" >/dev/null
mkfs.ext4 -q -O ^orphan_file,^metadata_csum_seed -L pearlos-root "${LOOP}p3"
MNT="$WORK/mnt"; mkdir -p "$MNT"
mount "${LOOP}p3" "$MNT"
cp -a "$ROOT/." "$MNT/"
mkdir -p "$MNT/boot/efi"
# ESP is not mounted: build host kernel has no vfat; files are written with mtools
export MTOOLS_SKIP_CHECK=1
mmd -i "${LOOP}p2" ::/EFI ::/EFI/BOOT
mcopy -i "${LOOP}p2" "$SRC/overlay/etc/pearl/pearl.conf.default" ::/pearl.conf
[ -f "$SRC/README.md" ] && mcopy -i "${LOOP}p2" "$SRC/README.md" ::/README.txt
for f in "$SRC"/overlay/etc/pearl/pearl.conf.*; do mcopy -o -i "${LOOP}p2" "$f" ::/$(basename "$f"); done
mcopy -o -i "${LOOP}p2" "$SRC/install-to-disk.sh" ::/install-to-disk.sh

ROOTUUID=$(blkid -s UUID -o value "${LOOP}p3")
EFIUUID=$(blkid -s UUID -o value "${LOOP}p2")
cat > "$MNT/etc/fstab" <<EOF
UUID=$ROOTUUID  /          ext4  errors=remount-ro  0 1
UUID=$EFIUUID   /boot/efi  vfat  uid=0,fmask=0177,dmask=0077         0 2
EOF

for m in dev proc sys; do mount --bind /$m "$MNT/$m"; done
rm -f "$MNT/etc/resolv.conf"; cp -L /etc/resolv.conf "$MNT/etc/resolv.conf"
chroot "$MNT" grub-install --target=i386-pc --boot-directory=/boot --recheck "$LOOP"
cat > "$WORK/early.cfg" <<'EOF'
insmod part_gpt
insmod fat
search --no-floppy --label PEARLOS --set=root
configfile /grub.cfg
EOF
cat > "$WORK/esp-grub.cfg" <<EOF
set timeout=3
menuentry "VaporwaveOS" {
    linux /vmlinuz root=UUID=$ROOTUUID ro nomodeset
    initrd /initrd.img
}
EOF
grub-mkstandalone -O x86_64-efi -o "$WORK/BOOTX64.EFI" "boot/grub/grub.cfg=$WORK/early.cfg"
mcopy -o -i "${LOOP}p2" "$WORK/BOOTX64.EFI" ::/EFI/BOOT/BOOTX64.EFI
mcopy -o -i "${LOOP}p2" "$WORK/esp-grub.cfg" ::/grub.cfg
mcopy -o -i "${LOOP}p2" "$MNT/boot/vmlinuz-6.8.0-"*"-generic" ::/vmlinuz
mcopy -o -i "${LOOP}p2" "$MNT/boot/initrd.img-6.8.0-"*"-generic" ::/initrd.img
mdir -i "${LOOP}p2" -/
# also copy kernel to ESP? no, grub reads /boot from ext4
cat > "$MNT/etc/default/grub" <<'EOF'
GRUB_DEFAULT=0
GRUB_TIMEOUT=3
GRUB_DISTRIBUTOR="VaporwaveOS"
GRUB_CMDLINE_LINUX_DEFAULT=""
GRUB_CMDLINE_LINUX="nomodeset"
EOF
chroot "$MNT" update-grub
chroot "$MNT" update-initramfs -u -k all
ln -sf ../run/systemd/resolve/stub-resolv.conf "$MNT/etc/resolv.conf"
for m in dev proc sys; do umount -lf "$MNT/$m"; done
sync
ls -la "$MNT/boot" "$MNT/boot/grub" | head -20
cleanup; trap - EXIT
xz -T0 -k -f "$OUT"
ls -lh "$OUT" "$OUT.xz"
