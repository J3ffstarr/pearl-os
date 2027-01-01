#!/bin/bash
# PearlOS security setup, run at every boot by pearl-boot (as root).
. /usr/local/sbin/pearl-common.sh
load_conf
S=/var/lib/pearlos
mkdir -p "$S"
chmod 700 "$S"

lower() { echo "$1" | tr 'A-Z' 'a-z'; }

# ---------- SSH password ----------
P=$(cfg SSH_PASSWORD)
KEYONLY=$(lower "$(cfg_default SSH_PASSWORD_LOGIN yes)")
if [ -n "$P" ]; then
  echo "miner:$P" | chpasswd && log "SSH password set from pearl.conf"
  sed -i -E '/^[[:space:]]*SSH_PASSWORD[[:space:]]*=/d' "$PEARL_CONF" 2>/dev/null
  rm -f "$S/initial-password"
  touch "$S/password-initialized"
elif [ ! -f "$S/password-initialized" ]; then
  NEW=$(tr -dc 'A-HJ-NP-Za-km-z2-9' < /dev/urandom | head -c 14)
  echo "miner:$NEW" | chpasswd
  echo "$NEW" > "$S/initial-password"
  chmod 600 "$S/initial-password"
  touch "$S/password-initialized"
  log "generated random password for user miner (shown on the tty1 display)"
fi
# never allow the old default password
if python3 - <<'EOF'
import crypt, spwd, sys
try:
    h = spwd.getspnam("miner").sp_pwdp
except Exception:
    sys.exit(1)
sys.exit(0 if h and crypt.crypt("pearl", h) == h else 1)
EOF
then
  NEW=$(tr -dc 'A-HJ-NP-Za-km-z2-9' < /dev/urandom | head -c 14)
  echo "miner:$NEW" | chpasswd
  echo "$NEW" > "$S/initial-password"; chmod 600 "$S/initial-password"
  log "default password miner/pearl was still set; replaced with a random password"
fi

# ---------- SSH keys / password login ----------
K=$(cfg SSH_AUTHORIZED_KEY)
install -d -m 700 -o miner -g miner /home/miner/.ssh
if [ -n "$K" ]; then
  touch /home/miner/.ssh/authorized_keys
  grep -qxF "$K" /home/miner/.ssh/authorized_keys || echo "$K" >> /home/miner/.ssh/authorized_keys
fi
chown miner:miner /home/miner/.ssh/authorized_keys 2>/dev/null
chmod 600 /home/miner/.ssh/authorized_keys 2>/dev/null

if [ "$KEYONLY" = no ] || [ "$KEYONLY" = false ]; then
  if [ -s /home/miner/.ssh/authorized_keys ]; then
    cat > /etc/ssh/sshd_config.d/10-pearl.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
PubkeyAuthentication yes
EOF
    echo 'miner ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/miner
    log "SSH key-only mode enabled"
  else
    log "SSH_PASSWORD_LOGIN=no ignored: no SSH_AUTHORIZED_KEY configured"
    KEYONLY=yes
  fi
fi
if [ "$KEYONLY" != no ] && [ "$KEYONLY" != false ]; then
  cat > /etc/ssh/sshd_config.d/10-pearl.conf <<'EOF'
PasswordAuthentication yes
PermitRootLogin no
EOF
  echo 'miner ALL=(ALL) ALL' > /etc/sudoers.d/miner
fi
chmod 0440 /etc/sudoers.d/miner
systemctl reload --no-block ssh 2>/dev/null || systemctl reload --no-block sshd 2>/dev/null || true

# ---------- firewall ----------
WEB=$(cfg_default WEB_PORT 8080)
ROLE=$(lower "$(cfg_default RIG_PROFILE portable)")
if [ "$ROLE" = home-rig ]; then
  NETS=$(cfg_default LAN_SUBNET 192.168.1.0/24)
  nmcli radio wifi off >/dev/null 2>&1
  rfkill block wifi 2>/dev/null
else
  NETS="192.168.0.0/16 10.0.0.0/8 172.16.0.0/12"
  nmcli radio wifi on >/dev/null 2>&1
  rfkill unblock wifi 2>/dev/null
fi
if command -v ufw >/dev/null; then
  ufw --force reset >/dev/null 2>&1
  ufw default deny incoming >/dev/null
  ufw default allow outgoing >/dev/null
  for net in $NETS; do
    ufw allow from $net to any port 22 proto tcp >/dev/null
    ufw allow from $net to any port "$WEB" proto tcp >/dev/null
  done
  ufw --force enable >/dev/null
  log "firewall: role $ROLE, allowed sources: $NETS"
fi

# ---------- wallet change detection ----------
WAL=$(cfg WALLET)
H=$(printf '%s' "$WAL" | sha256sum | cut -d' ' -f1)
if [ -f "$S/wallet.sha256" ]; then
  OLD=$(cat "$S/wallet.sha256")
  if [ "$OLD" != "$H" ]; then
    echo "$(date '+%F %T') WALLET CHANGED (hash $OLD -> $H)" >> "$S/wallet-changed"
    echo "$(date '+%F %T') WALLET CHANGED" >> /var/log/pearl/pearl.log
    logger -t pearl "WALLET CHANGED in $PEARL_CONF"
    touch "$S/wallet-alert"
  fi
fi
echo "$H" > "$S/wallet.sha256"
exit 0
