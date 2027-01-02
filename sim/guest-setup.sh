#!/bin/bash
set -euo pipefail
echo "[sim-setup] starting"

# Parse pearl_scenario and pearl_mode from /proc/cmdline
SCENARIO=$(tr ' ' '\n' < /proc/cmdline | awk -F= '$1=="pearl_scenario"{print $2}' | tail -1)
MODE=$(tr ' ' '\n' < /proc/cmdline | awk -F= '$1=="pearl_mode"{print $2}' | tail -1)
SCENARIO="${SCENARIO:-single-adapter-good}"
MODE="${MODE:-baseline}"
echo "[sim-setup] scenario=$SCENARIO mode=$MODE"

# 1. Install overlay for the selected mode (baseline vs fixed)
if [ "$MODE" = "fixed" ]; then
  OV=/mnt/sim/fixed-overlay
else
  OV=/mnt/sim/baseline-overlay
fi
cp -a "$OV/usr/local/sbin/." /usr/local/sbin/
cp -a "$OV/etc/systemd/system/." /etc/systemd/system/
[ -d "$OV/etc/NetworkManager/dispatcher.d" ] && cp -a "$OV/etc/NetworkManager/dispatcher.d/." /etc/NetworkManager/dispatcher.d/
[ -d "$OV/etc/NetworkManager/conf.d" ] && cp -a "$OV/etc/NetworkManager/conf.d/." /etc/NetworkManager/conf.d/
chmod 0755 /usr/local/sbin/pearl-* /usr/local/sbin/pearl-common.sh 2>/dev/null || true

# Disable heavy/unused services in headless QEMU
systemctl disable pearl-display.service fail2ban.service pearl-fan.service pearl-safety.service pearl-bootorder.service 2>/dev/null || true
rm -f /etc/systemd/system/multi-user.target.wants/pearl-display.service       /etc/systemd/system/multi-user.target.wants/fail2ban.service       /etc/systemd/system/multi-user.target.wants/pearl-fan.service       /etc/systemd/system/multi-user.target.wants/pearl-safety.service       /etc/systemd/system/multi-user.target.wants/pearl-bootorder.service

# Speed up netwatch polling inside the sim
mkdir -p /etc/systemd/system/pearl-netwatch.service.d
cat > /etc/systemd/system/pearl-netwatch.service.d/sim.conf <<'EOF'
[Service]
Environment=PEARL_NETWATCH_INTERVAL=4
EOF

# 2. Install mock SRBMiner-MULTI (no GPU in QEMU; makes real TCP stratum connection)
mkdir -p /opt/pearl/srbminer/SRBMiner-Multi-4-0-1
cp /mnt/sim/mock-srbminer.py /opt/pearl/srbminer/SRBMiner-Multi-4-0-1/SRBMiner-MULTI
chmod 0755 /opt/pearl/srbminer/SRBMiner-Multi-4-0-1/SRBMiner-MULTI

# 3. Write scenario pearl.conf (and remove any stale pearl.conf on ESP so /etc/pearl/pearl.conf is used)
# Ensure /etc/pearl/pearl.conf is found first by removing /boot/efi/pearl.conf if mounted
rm -f /boot/efi/pearl.conf /boot/pearlcfg/pearl.conf 2>/dev/null || true
mkdir -p /etc/pearl /var/lib/pearlos /var/log/pearl
rm -f /var/lib/pearlos/last-wifi /var/log/pearl/net-events.log /var/log/pearl/srbminer.log

case "$SCENARIO" in
  wrong-pw-blocked-fallback)
    RADIOS=4
    WIFI1_PASS="WrongHomePass999"
    ;;
  dual-adapter-blocked-route)
    RADIOS=4
    WIFI1_PASS="GoodHotspot123"
    ;;
  single-adapter-good)
    RADIOS=3
    WIFI1_PASS="GoodHotspot123"
    ;;
  *)
    echo "[sim-setup] unknown scenario: $SCENARIO"; exit 1
    ;;
esac

cat > /etc/pearl/pearl.conf <<EOF
WALLET=prl1simtestwallet0000000000000000000000000000000000000000000000
POOL=pearl-ca1.luckypool.io:3360
POOL_AUTO_BACKUPS=no
PASSWORD=x
TLS=false
ALGO=pearlhash
WORKER_NAME=3DBRICK
SRBMINER_VERSION=4.0.1
PROFILE=none
RIG_PROFILE=portable
TIMEZONE=America/Edmonton
NET_WAIT_SECONDS=8
REPORT_SECONDS=4
DASHBOARD_URL=http://dashboard.pearl.test:8190
DASHBOARD_TOKEN=sim-test-token-12345
CONTROL_TOKEN=sim-ctrl-token-12345
WIFI_COUNTRY=CA
WIFI1_SSID=Courtoreillewifi
WIFI1_PASSWORD=$WIFI1_PASS
WIFI1_PRIORITY=20
WIFI2_SSID="Ralcomm Wireless"
WIFI2_PASSWORD="Ralcomm Wireless"
WIFI2_PRIORITY=10
EOF
# Also write to PEARLOS FAT partition if present so pearl_find_config() loads the exact same conf
DEV=$(blkid -L PEARLOS 2>/dev/null || true)
if [ -n "$DEV" ]; then
  mkdir -p /boot/pearlcfg
  mount "$DEV" /boot/pearlcfg 2>/dev/null || true
  cp /etc/pearl/pearl.conf /boot/pearlcfg/pearl.conf 2>/dev/null || true
fi

# 4. Load mac80211_hwsim and build 2 simulated APs in isolated netns
modprobe mac80211_hwsim radios="$RADIOS"
sleep 1

# Find phy/wlan mappings
PHY0=$(cat /sys/class/net/wlan0/phy80211/name)
PHY1=$(cat /sys/class/net/wlan1/phy80211/name)

ip netns add ap_good
ip netns add ap_blocked
iw phy "$PHY0" set netns name ap_good
iw phy "$PHY1" set netns name ap_blocked

# --- ap_good: Courtoreillewifi (WPA2-PSK: GoodHotspot123), working DNS + pool + dashboard + 1.1.1.1 ---
ip netns exec ap_good ip link set lo up
ip netns exec ap_good ip addr add 1.1.1.1/32 dev lo
ip netns exec ap_good ip link set wlan0 up
ip netns exec ap_good ip addr add 10.186.215.1/24 dev wlan0
cat > /run/ap_good_wpa.conf <<'EOF'
ctrl_interface=/run/wpa_ap_good
country=CA
network={
    ssid="Courtoreillewifi"
    mode=2
    frequency=2412
    proto=RSN
    key_mgmt=WPA-PSK
    pairwise=CCMP
    group=CCMP
    psk="GoodHotspot123"
}
EOF
ip netns exec ap_good wpa_supplicant -B -D nl80211 -i wlan0 -c /run/ap_good_wpa.conf -f /run/ap_good_wpa.log
ip netns exec ap_good dnsmasq --interface=wlan0 --bind-interfaces --listen-address=10.186.215.1   --dhcp-range=10.186.215.10,10.186.215.50,12h   --dhcp-option=3,10.186.215.1 --dhcp-option=6,10.186.215.1   --no-resolv --no-hosts   --address=/pearl-ca1.luckypool.io/10.186.215.1   --address=/dashboard.pearl.test/10.186.215.1   --address=/github.com/10.186.215.1   --pid-file=/run/dnsmasq_good.pid --dhcp-leasefile=/run/dnsmasq_good.leases
ip netns exec ap_good nohup python3 /mnt/sim/fake-services.py >/run/fake-services.log 2>&1 &

# --- ap_blocked: Ralcomm Wireless (WPA2-PSK: Ralcomm Wireless), gateway responds to ping but blocks outbound/pool/dashboard ---
ip netns exec ap_blocked ip link set lo up
ip netns exec ap_blocked ip link set wlan1 up
ip netns exec ap_blocked ip addr add 10.41.4.1/24 dev wlan1
cat > /run/ap_blocked_wpa.conf <<'EOF'
ctrl_interface=/run/wpa_ap_blocked
country=CA
network={
    ssid="Ralcomm Wireless"
    mode=2
    frequency=2437
    proto=RSN
    key_mgmt=WPA-PSK
    pairwise=CCMP
    group=CCMP
    psk="Ralcomm Wireless"
}
EOF
ip netns exec ap_blocked wpa_supplicant -B -D nl80211 -i wlan1 -c /run/ap_blocked_wpa.conf -f /run/ap_blocked_wpa.log
ip netns exec ap_blocked dnsmasq --interface=wlan1 --bind-interfaces --listen-address=10.41.4.1   --dhcp-range=10.41.4.88,10.41.4.100,12h   --dhcp-option=3,10.41.4.1 --dhcp-option=6,10.41.4.1   --no-resolv --no-hosts   --address=/pearl-ca1.luckypool.io/10.41.4.1   --address=/dashboard.pearl.test/10.41.4.1   --pid-file=/run/dnsmasq_blocked.pid --dhcp-leasefile=/run/dnsmasq_blocked.leases

sleep 1
echo "[sim-setup] APs up! Remaining guest radios:"
iw dev | grep -E "Interface|phy#" || true
echo "[sim-setup] /etc/resolv.conf before boot:"
ls -la /etc/resolv.conf; cat /etc/resolv.conf || true
