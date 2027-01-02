#!/bin/bash
# PearlOS installer: turns a fresh Ubuntu Server 24.04 (or the PearlOS image rootfs) into the mining OS.
# Usage: sudo ./install.sh            (on a running Ubuntu Server install)
#        sudo ./install.sh --rootfs /mnt/target   (offline, used by build-image.sh)
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
ROOT=""
if [ "${1:-}" = "--rootfs" ]; then ROOT="$2"; fi
R() { echo "$ROOT$1"; }

if [ "$(id -u)" != 0 ]; then echo "run as root: sudo $0"; exit 1; fi

NVIDIA_PKG="${NVIDIA_PKG:-nvidia-driver-595-open}"
SRB_VER="4.0.1"; SRB_TAG="4-0-1"; SRB_MD5="ff9597e0447f03cec0d0fd4ac69e54c8"

export DEBIAN_FRONTEND=noninteractive
if [ -z "$ROOT" ]; then
  apt-get update
  apt-get install -y linux-generic "$NVIDIA_PKG" openssh-server python3 curl ca-certificates pciutils \
     ethtool htop nano jq xz-utils network-manager wpasupplicant iw wireless-regdb linux-firmware rfkill fail2ban ufw iputils-ping
else
  # offline rootfs: bind mounts for chroot
  for m in dev proc sys; do mount --bind /$m "$ROOT/$m"; done
  rm -f "$ROOT/etc/resolv.conf"; cp -L /etc/resolv.conf "$ROOT/etc/resolv.conf"
  trap 'ln -sf ../run/systemd/resolve/stub-resolv.conf "$ROOT/etc/resolv.conf" 2>/dev/null || true; for m in dev proc sys; do umount -lf "$ROOT/$m" 2>/dev/null || true; done' EXIT
  chroot "$ROOT" bash -c "export DEBIAN_FRONTEND=noninteractive; apt-get update && apt-get install -y linux-generic grub-pc-bin grub-efi-amd64-bin '$NVIDIA_PKG' openssh-server python3 curl ca-certificates pciutils ethtool htop nano jq xz-utils dosfstools efibootmgr network-manager wpasupplicant iw wireless-regdb linux-firmware rfkill fail2ban ufw iputils-ping"
fi

CH() { if [ -z "$ROOT" ]; then bash -c "$1"; else chroot "$ROOT" bash -c "$1"; fi; }

# user
CH 'id miner >/dev/null 2>&1 || useradd -m -s /bin/bash -G sudo miner'
CH 'passwd -l miner || true'  # random password is generated on first boot
CH 'passwd -l root || true'

# files
mkdir -p "$(R /etc/pearl)" "$(R /opt/pearl/srbminer)" "$(R /var/log/pearl)" "$(R /var/lib/pearl)" \
         "$(R /usr/local/sbin)" "$(R /etc/systemd/system)" "$(R /etc/sudoers.d)" "$(R /etc/ssh/sshd_config.d)" \
         "$(R /etc/profile.d)" "$(R /etc/systemd/system/getty@tty1.service.d)"
cp -a "$SRC/overlay/usr/local/sbin/." "$(R /usr/local/sbin/)"
cp -a "$SRC/overlay/etc/systemd/system/." "$(R /etc/systemd/system/)"
cp -a "$SRC/overlay/etc/profile.d/." "$(R /etc/profile.d/)"
install -m 0440 "$SRC/overlay/etc/sudoers.d/miner" "$(R /etc/sudoers.d/miner)"
install -m 0644 "$SRC/overlay/etc/ssh/sshd_config.d/10-pearl.conf" "$(R /etc/ssh/sshd_config.d/10-pearl.conf)"
[ -f "$(R /etc/pearl/pearl.conf)" ] || install -m 0644 "$SRC/overlay/etc/pearl/pearl.conf.default" "$(R /etc/pearl/pearl.conf)"
chmod 0755 "$(R /usr/local/sbin)"/pearl-*
chmod 0755 "$(R /usr/local/sbin/pearl-common.sh)"

# pinned SRBMiner
if [ ! -x "$(R /opt/pearl/srbminer/SRBMiner-Multi-$SRB_TAG/SRBMiner-MULTI)" ]; then
  TGZ="$SRC/cache/SRBMiner-Multi-$SRB_TAG-Linux.tar.gz"
  if [ ! -f "$TGZ" ]; then
    mkdir -p "$SRC/cache"
    curl -fsSL -o "$TGZ" "https://github.com/doktor83/SRBMiner-Multi/releases/download/$SRB_VER/SRBMiner-Multi-$SRB_TAG-Linux.tar.gz"
  fi
  echo "$SRB_MD5  $TGZ" | md5sum -c --quiet || { echo "SRBMiner MD5 mismatch"; exit 1; }
  tar xzf "$TGZ" -C "$(R /opt/pearl/srbminer)"
fi

# disable cloud-init network surprises? keep netplan DHCP default
CH 'rm -f /etc/ssh/sshd_config.d/60-cloudimg-settings.conf; rm -f /etc/ssh/ssh_host_*' # host keys are generated per rig on first boot
CH 'systemctl enable pearl-bootorder.service 2>/dev/null || true'
CH 'systemctl enable ssh fail2ban pearl-sshkeys NetworkManager pearl-boot pearl-display pearl-fan pearl-safety pearl-miner pearl-watchdog pearl-status pearl-gpu-recover.timer pearl-report pearl-netwatch'
CH 'systemctl disable apt-daily.timer apt-daily-upgrade.timer unattended-upgrades 2>/dev/null || true'
CH 'systemctl set-default multi-user.target'
CH 'systemctl mask getty@tty1.service 2>/dev/null || true'  # tty1 shows the PearlOS display; tty2 is a login
# Network: NetworkManager manages Ethernet (DHCP) and Wi-Fi
mkdir -p "$(R /etc/netplan)" "$(R /var/lib/pearlos)" "$(R /etc/NetworkManager/conf.d)"
rm -f "$(R /etc/netplan)/"*.yaml
cat > "$(R /etc/netplan/01-pearl-nm.yaml)" <<'EOF'
network:
  version: 2
  renderer: NetworkManager
EOF
chmod 600 "$(R /etc/netplan/01-pearl-nm.yaml)"
cat > "$(R /etc/NetworkManager/conf.d/10-pearl.conf)" <<'EOF'
[main]
plugins=keyfile
[device]
wifi.scan-rand-mac-address=no
[keyfile]
unmanaged-devices=interface-name:docker*;interface-name:veth*
EOF
mkdir -p "$(R /etc/NetworkManager/dispatcher.d)"; install -m 0755 "$SRC/overlay/etc/NetworkManager/dispatcher.d/90-pearl-last-wifi" "$(R /etc/NetworkManager/dispatcher.d/90-pearl-last-wifi)"
chmod 0755 "$(R /etc/NetworkManager/dispatcher.d/90-pearl-last-wifi)"
mkdir -p "$(R /etc/NetworkManager/conf.d)"
install -m 0644 "$SRC/overlay/etc/NetworkManager/conf.d/pearl-wifi-powersave.conf" "$(R /etc/NetworkManager/conf.d/pearl-wifi-powersave.conf)"
mkdir -p "$(R /etc/systemd/logind.conf.d)" "$(R /etc/modules-load.d)"
install -m 0644 "$SRC/overlay/etc/systemd/logind.conf.d/pearl-power.conf" "$(R /etc/systemd/logind.conf.d/pearl-power.conf)"
install -m 0644 "$SRC/overlay/etc/modules-load.d/pearl-acpi-button.conf" "$(R /etc/modules-load.d/pearl-acpi-button.conf)"
mkdir -p "$(R /etc/systemd/system.conf.d)"
printf "[Manager]\nDefaultTimeoutStopSec=10s\n" > "$(R /etc/systemd/system.conf.d/pearl-fast-stop.conf)"
install -m 0644 "$SRC/overlay/etc/pearl/update-signing.pub" "$(R /etc/pearl/update-signing.pub)"
echo "${PEARLOS_VERSION:-v2027.01.01-report}" > "$(R /etc/pearl/version)"
CH 'systemctl disable systemd-networkd-wait-online.service 2>/dev/null || true'
CH 'systemctl enable NetworkManager-wait-online.service 2>/dev/null || true'

mkdir -p "$(R /etc/fail2ban)"
cat > "$(R /etc/fail2ban/jail.local)" <<'EOF'
[DEFAULT]
bantime = 1h
findtime = 10m
maxretry = 5
backend = systemd

[sshd]
enabled = true
EOF
chmod 0755 "$(R /usr/local/sbin/pearl-security.sh)"
echo "VaporwaveOS install complete. Config: /etc/pearl/pearl.conf (or pearl.conf on the PEARLOS partition)."
