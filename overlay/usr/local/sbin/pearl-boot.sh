#!/bin/bash
# Early boot: pick up hostname/timezone/ssh password from config, and ensure
# unproven OC/fan probation settings never survive a reboot.
. /usr/local/sbin/pearl-common.sh
load_conf
W=$(cfg WORKER_NAME)
if [ -n "$W" ]; then
  H=$(echo "$W" | tr ' _' '--' | tr -cd 'A-Za-z0-9-')
  [ -n "$H" ] && [ "$(hostname)" != "$H" ] && hostnamectl set-hostname "$H" 2>/dev/null
fi
TZ_=$(cfg TIMEZONE); [ -n "$TZ_" ] && [ -f "/usr/share/zoneinfo/$TZ_" ] && ln -sf "/usr/share/zoneinfo/$TZ_" /etc/localtime
mkdir -p /var/log/pearl /var/lib/pearlos
if [ -x /usr/local/sbin/pearl-safety.py ]; then
  /usr/local/sbin/pearl-safety.py --boot || log "safety boot check failed"
fi
/usr/local/sbin/pearl-wifi.sh || log "Wi-Fi setup failed"
/usr/local/sbin/pearl-security.sh || log "security setup failed"
exit 0
