#!/bin/bash
# PearlOS Wi-Fi: turn WIFI1..WIFI10 entries in pearl.conf into NetworkManager profiles.
# Last successfully connected SSID (saved by the NM dispatcher) gets the highest priority.
. /usr/local/sbin/pearl-common.sh
load_conf
STATE_DIR=/var/lib/pearlos
LAST_FILE=$STATE_DIR/last-wifi
mkdir -p "$STATE_DIR"
NMDIR=/etc/NetworkManager/system-connections

command -v nmcli >/dev/null || { log "NetworkManager not installed, skipping Wi-Fi setup"; exit 0; }
if [ "$(cfg_default RIG_PROFILE portable | tr 'A-Z' 'a-z')" = home-rig ]; then
  nmcli radio wifi off >/dev/null 2>&1
  log "RIG_PROFILE=home-rig: Wi-Fi disabled (Ethernet only)"
  exit 0
fi

for i in $(seq 1 30); do nmcli -t general >/dev/null 2>&1 && break; sleep 2; done

COUNTRY=$(cfg WIFI_COUNTRY)
[ -n "$COUNTRY" ] && iw reg set "$COUNTRY" 2>/dev/null

LAST=""
[ -f "$LAST_FILE" ] && LAST=$(cat "$LAST_FILE")

declare -A WANT
count=0
for n in $(seq 1 10); do
  SSID=$(cfg WIFI${n}_SSID)
  [ -z "$SSID" ] && continue
  PASS=$(cfg WIFI${n}_PASSWORD)
  PRIO=$(cfg WIFI${n}_PRIORITY)
  HIDDEN=$(cfg WIFI${n}_HIDDEN)
  [[ "$PRIO" =~ ^-?[0-9]+$ ]] || PRIO=$((10 - n))
  if [ -n "$LAST" ] && [ "$SSID" = "$LAST" ]; then PRIO=100; fi
  NAME="pearl-wifi-$n"
  WANT[$NAME]=1
  count=$((count+1))

  if nmcli -t -f NAME connection show | grep -qx "$NAME"; then
    nmcli connection modify "$NAME" 802-11-wireless.ssid "$SSID" connection.autoconnect yes \
      connection.autoconnect-priority "$PRIO" >/dev/null
  else
    nmcli connection add type wifi con-name "$NAME" ssid "$SSID" connection.autoconnect yes \
      connection.autoconnect-priority "$PRIO" ipv4.method auto ipv6.method auto >/dev/null
  fi
  if [ -n "$PASS" ]; then
    nmcli connection modify "$NAME" wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PASS" >/dev/null 2>&1 \
      || log "Wi-Fi $n: could not set password (WPA passwords must be 8-63 characters)"
  else
    nmcli connection modify "$NAME" remove wifi-sec 2>/dev/null || nmcli connection modify "$NAME" wifi-sec.key-mgmt none 2>/dev/null || true
  fi
  case "$HIDDEN" in
    yes|true|1) nmcli connection modify "$NAME" 802-11-wireless.hidden yes >/dev/null ;;
    *) nmcli connection modify "$NAME" 802-11-wireless.hidden no >/dev/null ;;
  esac
  chmod 600 "$NMDIR/$NAME.nmconnection" 2>/dev/null
  log "Wi-Fi $n: SSID '$SSID' priority $PRIO"
done

for f in "$NMDIR"/pearl-wifi-*.nmconnection; do
  [ -e "$f" ] || continue
  NAME=$(basename "$f" .nmconnection)
  if [ -z "${WANT[$NAME]:-}" ]; then nmcli connection delete "$NAME" >/dev/null 2>&1; log "removed $NAME"; fi
done

nmcli connection reload >/dev/null 2>&1
nmcli radio wifi on >/dev/null 2>&1
rfkill unblock wifi 2>/dev/null

while IFS=: read -r name type; do
  [ "$type" = "802-3-ethernet" ] && nmcli connection modify "$name" ipv4.route-metric 100 ipv6.route-metric 100 >/dev/null 2>&1
done < <(nmcli -t -f NAME,TYPE connection show)

[ $count = 0 ] && log "no Wi-Fi networks configured in $PEARL_CONF"
exit 0
