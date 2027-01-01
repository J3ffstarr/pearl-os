#!/bin/bash
# pearl-netwatch: Wi-Fi power-save off + Wi-Fi/gateway watchdog, and a disconnect event log.
# Events go to /var/log/pearl/net-events.log (one JSON object per line) and are sent to the
# Pearl Rigs dashboard by pearl-report, which shows them under ALERTS.
. /usr/local/sbin/pearl-common.sh
EVENTS=/var/log/pearl/net-events.log
mkdir -p /var/log/pearl /var/lib/pearlos
INTERVAL=${PEARL_NETWATCH_INTERVAL:-15}

event() {  # kind message
  python3 - "$1" "$2" "$EVENTS" <<'PY'
import json, sys, time
kind, msg, path = sys.argv[1:4]
with open(path, "a") as f:
    f.write(json.dumps({"at": int(time.time()), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "msg": msg}) + "\n")
PY
  logger -t pearl-netwatch "$1: $2"
  # keep the log bounded
  if [ "$(wc -l < "$EVENTS" 2>/dev/null || echo 0)" -gt 2000 ]; then tail -n 1000 "$EVENTS" > "$EVENTS.tmp" && mv "$EVENTS.tmp" "$EVENTS"; fi
}

ensure_powersave_off() {
  local f=/etc/NetworkManager/conf.d/pearl-wifi-powersave.conf changed=0
  if ! grep -qs 'wifi.powersave *= *2' "$f"; then
    mkdir -p /etc/NetworkManager/conf.d
    printf '# PearlOS: disable Wi-Fi power saving (2 = disabled).\n[connection]\nwifi.powersave = 2\n' > "$f"
    changed=1
  fi
  local n
  for n in $(nmcli -t -f NAME,TYPE connection show 2>/dev/null | awk -F: '$2=="802-11-wireless"{print $1}'); do
    if [ "$(nmcli -g 802-11-wireless.powersave connection show "$n" 2>/dev/null)" != 2 ]; then
      nmcli connection modify "$n" 802-11-wireless.powersave 2 >/dev/null 2>&1 && changed=1
    fi
  done
  for d in /sys/class/net/wl*; do
    [ -e "$d" ] && iw dev "$(basename "$d")" set power_save off >/dev/null 2>&1
  done
  if [ $changed = 1 ]; then
    nmcli general reload conf >/dev/null 2>&1 || systemctl reload NetworkManager >/dev/null 2>&1
    event powersave "Wi-Fi power saving disabled"
  fi
}

wifi_dev() { nmcli -t -f DEVICE,TYPE device status 2>/dev/null | awk -F: '$2=="wifi"{print $1; exit}'; }
wifi_state() { local d; d=$(wifi_dev); [ -n "$d" ] && nmcli -g GENERAL.STATE device show "$d" 2>/dev/null | cut -d' ' -f1; }
eth_up() { nmcli -t -f DEVICE,TYPE,STATE device status 2>/dev/null | awk -F: '$2=="ethernet" && $3=="connected"{f=1} END{exit !f}'; }
gateway() { ip route show default 2>/dev/null | awk '/default/{print $3; exit}'; }

reconnect_wifi() {
  local d; d=$(wifi_dev)
  event wifi-reconnect "Wi-Fi watchdog: reconnecting ($1)"
  nmcli radio wifi on >/dev/null 2>&1
  rfkill unblock wifi >/dev/null 2>&1
  if [ -n "$d" ]; then
    nmcli device connect "$d" >/dev/null 2>&1 && return 0
  fi
  # fall back: bring up the saved pearl Wi-Fi profiles, last-used first
  local c
  for c in $(nmcli -t -f NAME connection show 2>/dev/null | grep '^pearl-wifi-'); do
    nmcli connection up "$c" >/dev/null 2>&1 && return 0
  done
  nmcli device wifi rescan >/dev/null 2>&1
  return 1
}

load_conf
apply_failover_once() {
  [ -f /var/lib/pearlos/failover-applied ] && return 0
  if [ -f /run/pearl/miner-args ] && ! grep -q 'pearl-ca2.luckypool.io\|lproute.com' /run/pearl/miner-args 2>/dev/null \
     && grep -q 'luckypool.io' /run/pearl/miner-args 2>/dev/null && [ ! -f /var/lib/pearlos/failover-applied ]; then
    if [ "$(cfg_default POOL_AUTO_BACKUPS yes)" != no ]; then
      event failover "Restarting miner once to enable LuckyPool failover pools"
      systemctl restart pearl-miner.service && touch /var/lib/pearlos/failover-applied
    fi
  fi
}

PROFILE=$(cfg_default RIG_PROFILE portable | tr 'A-Z' 'a-z')
ensure_powersave_off
event netwatch-start "network watchdog started"

wifi_down_since=0; gw_fail=0; gw_down=0; last_pool=""; pool_down_at=0; tick=0
prev_wifi=""
while true; do
  tick=$((tick+1))
  apply_failover_once
  [ $((tick % 20)) -eq 1 ] && ensure_powersave_off
  now=$(date +%s)

  if [ "$PROFILE" != home-rig ] && ! eth_up; then
    st=$(wifi_state)
    if [ -n "$st" ] && [ "$st" != 100 ]; then
      if [ $wifi_down_since = 0 ]; then
        wifi_down_since=$now
        reason=$(nmcli -t -f DEVICE,STATE,CONNECTION device status 2>/dev/null | grep "^$(wifi_dev):")
        event wifi-down "Wi-Fi link down (state $st${reason:+, $reason})"
      elif [ $((now - wifi_down_since)) -ge 30 ]; then
        reconnect_wifi "link down $((now - wifi_down_since))s"
        wifi_down_since=$now
      fi
    else
      if [ $wifi_down_since != 0 ]; then
        ssid=$(cat /var/lib/pearlos/last-wifi 2>/dev/null)
        event wifi-up "Wi-Fi reconnected after $((now - wifi_down_since))s${ssid:+ to $ssid}"
      fi
      wifi_down_since=0
    fi
  fi

  gw=$(gateway)
  if [ -z "$gw" ]; then
    gw_fail=$((gw_fail+1))
  elif ping -c 2 -W 2 "$gw" >/dev/null 2>&1; then
    gw_fail=0
    if [ $gw_down = 1 ]; then event gateway-up "Gateway $gw reachable again"; gw_down=0; fi
  else
    # gateway may ignore ping; check internet reachability before declaring it down
    if ping -c 1 -W 3 1.1.1.1 >/dev/null 2>&1 || curl -fsS --max-time 5 -o /dev/null https://github.com 2>/dev/null; then
      gw_fail=0
    else
      gw_fail=$((gw_fail+1))
    fi
  fi
  if [ $gw_fail -ge 3 ]; then
    if [ $gw_down = 0 ]; then event gateway-down "Gateway ${gw:-none} unreachable (no default route or no reply)"; gw_down=1; fi
    if [ "$PROFILE" != home-rig ] && ! eth_up; then reconnect_wifi "gateway unreachable"; fi
    gw_fail=0
  fi

  # pool connection changes from the local SRBMiner API
  pool_json=$(curl -s --max-time 4 http://127.0.0.1:21550 2>/dev/null)
  if [ -n "$pool_json" ]; then
    pstate=$(printf '%s' "$pool_json" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit()
a = (d.get("algorithms") or [{}])[0]
h = (a.get("hashrate") or {})
tot = h.get("1min", h.get("now", 0)) or 0
pool = a.get("pool")
if isinstance(pool, dict):
    pool = pool.get("pool")
print(("up" if float(tot) > 0 else "down") + "|" + str(pool or ""))
' 2>/dev/null)
    if [ -n "$pstate" ]; then
      ps=${pstate%%|*}; pp=${pstate#*|}
      if [ -n "$last_pool" ] && [ "$ps" != "$last_pool" ]; then
        if [ "$ps" = down ]; then
          pool_down_at=$now
          why=""
          [ -z "$gw" ] && why="no default route"
          [ $gw_down = 1 ] && why="gateway unreachable"
          [ $wifi_down_since != 0 ] && why="Wi-Fi link down"
          [ -z "$why" ] && why="network up, pool not responding or rejected (see miner log)"
          hint=$(grep -aiE 'pool|connect|disconnect|socket|timeout' /var/log/pearl/srbminer.log 2>/dev/null | tail -n 2 | tr '\n' ' ' | cut -c1-200)
          event pool-down "Pool disconnected ($pp): $why${hint:+ | miner: $hint}"
        else
          event pool-up "Pool connected again ($pp)$([ $pool_down_at -gt 0 ] && echo " after $((now - pool_down_at))s")"
        fi
      fi
      last_pool=$ps
    fi
  elif [ -n "$last_pool" ] && [ "$last_pool" != noapi ]; then
    event miner-api "Miner API not responding (miner stopped or restarting)"
    last_pool=noapi
  fi
  sleep "$INTERVAL"
done
