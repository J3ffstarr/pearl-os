#!/bin/bash
# Watchdog: restart SRBMiner if hashrate is 0 / API dead; reboot if restarts pile up.
# Also restarts the miner when pearl.conf changes.
. /usr/local/sbin/pearl-common.sh
HIST=$PEARL_PERSIST/watchdog-restarts
REBOOTS=$PEARL_PERSIST/watchdog-reboots
touch "$HIST"
zero_since=0
INTERVAL=${PEARL_WD_INTERVAL:-30}

api_hash() {
  curl -s --max-time 5 http://127.0.0.1:21550 | python3 -c '
import json,sys
try:
    d=json.load(sys.stdin)
except Exception:
    print("noapi"); sys.exit()
tot=0.0
for a in d.get("algorithms",[]) or []:
    h=a.get("hashrate",{}) or {}
    v=h.get("1min", h.get("now", 0)) or 0
    try: tot+=float(v)
    except Exception: pass
if not d.get("algorithms"):
    try: tot=float(d.get("hashrate_total_1min", d.get("hashrate_total_now",0)) or 0)
    except Exception: pass
print(tot)
' 2>/dev/null || echo noapi
}

miner_age() {
  local up now
  up=$(systemctl show -p ActiveEnterTimestampMonotonic --value pearl-miner.service 2>/dev/null)
  now=$(awk '{printf "%d", $1*1000000}' /proc/uptime)
  if [ -n "$up" ] && [ "$up" -gt 0 ] 2>/dev/null; then echo $(( (now - up) / 1000000 )); else echo 999999; fi
}

while true; do
  sleep "$INTERVAL"
  load_conf
  # wallet check while running
  WH=$(printf '%s' "$(cfg WALLET)" | sha256sum | cut -d' ' -f1)
  if [ -f /var/lib/pearlos/wallet.sha256 ]; then
    if [ "$(cat /var/lib/pearlos/wallet.sha256)" != "$WH" ]; then
      echo "$(date '+%F %T') WALLET CHANGED" >> /var/log/pearl/pearl.log
      logger -t pearl "WALLET CHANGED in $PEARL_CONF"
      touch /var/lib/pearlos/wallet-alert
      echo "$WH" > /var/lib/pearlos/wallet.sha256
    fi
  fi
  [ "$(cfg_default WATCHDOG_ENABLED yes)" = yes ] || continue
  ZS=$(cfg_default ZERO_HASHRATE_SECONDS 300)
  GRACE=$(cfg_default STARTUP_GRACE_SECONDS 240)
  RAR=$(cfg_default REBOOT_AFTER_RESTARTS 4)
  RWIN=$(cfg_default REBOOT_WINDOW_MINUTES 30)
  MAXRB=$(cfg_default MAX_WATCHDOG_REBOOTS 5)

  sum=$(md5sum "$PEARL_CONF" 2>/dev/null | cut -d' ' -f1)
  if [ -n "$sum" ]; then
    if [ -f "$PEARL_STATE/conf.md5" ] && [ "$(cat $PEARL_STATE/conf.md5)" != "$sum" ]; then
      echo "$sum" > "$PEARL_STATE/conf.md5"
      log "config changed, restarting miner"
      /usr/local/sbin/pearl-wifi.sh >/dev/null 2>&1 || true
      echo "$(date '+%F %T') config changed, restarting miner" >> /var/log/pearl/pearl.log
      systemctl restart pearl-miner.service
      zero_since=0; continue
    fi
    echo "$sum" > "$PEARL_STATE/conf.md5"
  fi

  # No network (e.g. Wi-Fi not connected yet): don't restart/reboot because of it.
  if ! ip route show default 2>/dev/null | grep -q default; then
    [ -f "$PEARL_STATE/nonet" ] || { log "watchdog: no network connection, waiting (no restarts/reboots)"; touch "$PEARL_STATE/nonet"; }
    zero_since=0; continue
  fi
  [ -f "$PEARL_STATE/nonet" ] && { log "watchdog: network is back"; rm -f "$PEARL_STATE/nonet"; }

  systemctl is-active --quiet pearl-miner.service || { zero_since=0; continue; }
  age=$(miner_age)
  [ "$age" -lt "$GRACE" ] && { zero_since=0; continue; }

  h=$(api_hash)
  bad=0
  if [ "$h" = noapi ] || [ -z "$h" ]; then bad=1
  elif awk -v h="$h" 'BEGIN{exit !(h<=0)}'; then bad=1; fi

  if [ $bad = 1 ]; then
    [ $zero_since = 0 ] && zero_since=$(date +%s)
    dur=$(( $(date +%s) - zero_since ))
    if [ "$dur" -ge "$ZS" ]; then
      cutoff=$(( $(date +%s) - RWIN*60 ))
      awk -v c="$cutoff" '$1>=c' "$HIST" > "$HIST.tmp" && mv "$HIST.tmp" "$HIST"
      cnt=$(wc -l < "$HIST")
      if [ "$cnt" -ge "$RAR" ]; then
        rb=$(cat "$REBOOTS" 2>/dev/null || echo 0)
        if [ "$MAXRB" -gt 0 ] && [ "$rb" -ge "$MAXRB" ]; then
          log "watchdog: $rb watchdog reboots already, not rebooting again; miner stopped"
          echo "$(date '+%F %T') watchdog: giving up after $rb reboots" >> /var/log/pearl/pearl.log
          systemctl stop pearl-miner.service
          sleep 3600
          continue
        fi
        echo $((rb+1)) > "$REBOOTS"
        : > "$HIST"
        log "watchdog: $cnt miner restarts in ${RWIN}min, rebooting"
        echo "$(date '+%F %T') watchdog reboot" >> /var/log/pearl/pearl.log
        sync; systemctl reboot
        sleep 120
      else
        log "watchdog: restarting miner (hashrate ${h} for ${dur}s)"
        echo "$(date '+%F %T') watchdog restart: hashrate ${h} for ${dur}s" >> /var/log/pearl/pearl.log
        date +%s >> "$HIST"
        systemctl restart pearl-miner.service
        zero_since=0
        sleep 60
      fi
    fi
  else
    zero_since=0
    rb=$(cat "$REBOOTS" 2>/dev/null || echo 0)
    if [ "$rb" -gt 0 ] && [ "$(miner_age)" -gt 1800 ]; then echo 0 > "$REBOOTS"; fi
  fi
done
