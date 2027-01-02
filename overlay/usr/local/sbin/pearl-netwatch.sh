#!/bin/bash
# pearl-netwatch: Wi-Fi power-save off, DNS sanity, internet-aware multi-adapter routing,
# blocked-network deprioritization/drop, saved-network cycling, and disconnect event log.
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
  if [ "$(wc -l < "$EVENTS" 2>/dev/null || echo 0)" -gt 2000 ]; then tail -n 1000 "$EVENTS" > "$EVENTS.tmp" && mv "$EVENTS.tmp" "$EVENTS"; fi
}

ensure_resolv_ok() {
  if [ ! -L /etc/resolv.conf ] || grep -qs '198\.18\.0\.53' /etc/resolv.conf 2>/dev/null; then
    ln -sf /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf
    systemctl --no-block start systemd-resolved.service >/dev/null 2>&1 || true
    event dns-repair "Repaired static /etc/resolv.conf -> /run/systemd/resolve/stub-resolv.conf"
  fi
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

# Probe actual outbound reachability (pool TCP + dashboard HTTP) bound strictly to a specific interface.
# Uses that interface's own DHCP DNS server so a lower-metric broken interface cannot poison resolution.
probe_iface_internet() {
  local dev="$1" pool_cfg="$2" dash_cfg="$3"
  python3 - "$dev" "$pool_cfg" "$dash_cfg" <<'PY'
import os, socket, struct, subprocess, sys, urllib.parse

dev, pool_cfg, dash_cfg = sys.argv[1:4]
SO_BINDTODEVICE = 25


def iface_dns(dev):
    try:
        out = subprocess.run(["nmcli", "-g", "IP4.DNS", "device", "show", dev],
                             capture_output=True, text=True, timeout=5).stdout
        servers = []
        for line in out.splitlines():
            for tok in line.replace("|", " ").split():
                tok = tok.strip()
                if tok and "." in tok:
                    servers.append(tok)
        return servers
    except Exception:
        return []


def dns_query_a(host, dns_ip, dev, timeout=3):
    # Minimal RFC1035 A-record query bound to dev
    try:
        socket.inet_aton(host)
        return host
    except OSError:
        pass
    tid = os.urandom(2)
    q = tid + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00"
    for label in host.strip(".").split("."):
        b = label.encode()
        q += bytes([len(b)]) + b
    q += b"\x00\x00\x01\x00\x01"
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.setsockopt(socket.SOL_SOCKET, SO_BINDTODEVICE, dev.encode() + b"\x00")
        s.sendto(q, (dns_ip, 53))
        resp, _ = s.recvfrom(512)
        if len(resp) < 12 or resp[:2] != tid:
            return None
        ancount = struct.unpack("!H", resp[6:8])[0]
        if ancount == 0:
            return None
        # Skip header + question
        idx = 12
        while idx < len(resp) and resp[idx] != 0:
            idx += resp[idx] + 1
        idx += 5
        for _ in range(ancount):
            if idx >= len(resp):
                break
            if (resp[idx] & 0xC0) == 0xC0:
                idx += 2
            else:
                while idx < len(resp) and resp[idx] != 0:
                    idx += resp[idx] + 1
                idx += 1
            if idx + 10 > len(resp):
                break
            rtype, rclass, ttl, rdlen = struct.unpack("!HHIH", resp[idx:idx+10])
            idx += 10
            if rtype == 1 and rdlen == 4 and idx + 4 <= len(resp):
                return socket.inet_ntoa(resp[idx:idx+4])
            idx += rdlen
    except Exception:
        return None
    finally:
        s.close()
    return None


def resolve_via_iface(host, dev):
    for d in iface_dns(dev):
        ip = dns_query_a(host, d, dev)
        if ip:
            return ip
    try:
        return socket.gethostbyname(host)
    except Exception:
        return None


def tcp_check(ip, port, dev, timeout=3):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.setsockopt(socket.SOL_SOCKET, SO_BINDTODEVICE, dev.encode() + b"\x00")
        s.connect((ip, port))
        return True
    except Exception:
        return False
    finally:
        s.close()


# 1. Check configured pool host:port
if pool_cfg:
    hp = pool_cfg.split("://")[-1].split("/")[0]
    host, _, ps = hp.partition(":")
    port = int(ps) if ps.isdigit() else 3360
    ip = resolve_via_iface(host, dev)
    if ip and tcp_check(ip, port, dev):
        sys.exit(0)

# 2. Check configured dashboard URL/home
if dash_cfg:
    u = urllib.parse.urlparse(dash_cfg if "://" in dash_cfg else "https://" + dash_cfg)
    host = u.hostname
    port = u.port or (443 if u.scheme == "https" else 80)
    if host:
        ip = resolve_via_iface(host, dev)
        if ip and tcp_check(ip, port, dev):
            sys.exit(0)

# 3. Fallback: ping 1.1.1.1 via this interface
r = subprocess.run(["ping", "-I", dev, "-c", "1", "-W", "2", "1.1.1.1"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
sys.exit(0 if r.returncode == 0 else 1)
PY
}

wifi_devs() { nmcli -t -f DEVICE,TYPE device status 2>/dev/null | awk -F: '$2=="wifi"{print $1}'; }
eth_up() { nmcli -t -f DEVICE,TYPE,STATE device status 2>/dev/null | awk -F: '$2=="ethernet" && $3=="connected"{f=1} END{exit !f}'; }
gateway() { ip route show default 2>/dev/null | awk '/default/{print $3; exit}'; }

# Cycle through all saved Wi-Fi profiles (skipping any currently-broken profile)
CYCLE_IDX=0
cycle_saved_wifi() {
  local skip_con="$1"
  local dev
  dev=$(wifi_devs | head -1)
  [ -n "$dev" ] || return 1
  nmcli radio wifi on >/dev/null 2>&1
  rfkill unblock wifi >/dev/null 2>&1
  nmcli device wifi rescan >/dev/null 2>&1 || true

  mapfile -t PROFS < <(nmcli -t -f NAME,TYPE connection show 2>/dev/null | awk -F: '$2=="802-11-wireless"{print $1}')
  local n=${#PROFS[@]}
  [ "$n" -gt 0 ] || return 1
  local i idx cand
  for i in $(seq 0 $((n - 1))); do
    idx=$(( (CYCLE_IDX + i) % n ))
    cand="${PROFS[$idx]}"
    [ "$n" -gt 1 ] && [ "$cand" = "$skip_con" ] && continue
    CYCLE_IDX=$(( (idx + 1) % n ))
    event wifi-cycle "Trying saved Wi-Fi profile: $cand"
    if nmcli connection up id "$cand" ifname "$dev" >/dev/null 2>&1; then
      return 0
    fi
  done
  return 1
}

# Inspect all connected Wi-Fi interfaces, prefer healthy ones, deprioritize/drop blocked ones.
manage_wifi_routing() {
  local pool_cfg dash_cfg
  pool_cfg=$(cfg POOL)
  dash_cfg=$(cfg DASHBOARD_URL)
  [ -n "$dash_cfg" ] || dash_cfg=$(cfg_default DASHBOARD_HOME "https://pearl-rigs-jeff.netlify.app/dashboard.json")

  local healthy_devs=() healthy_cons=() blocked_devs=() blocked_cons=()
  local dev con
  while IFS=: read -r dev typ st con; do
    [ "$typ" = "wifi" ] || continue
    [ "$st" = "connected" ] || continue
    [ -n "$con" ] || continue
    if probe_iface_internet "$dev" "$pool_cfg" "$dash_cfg"; then
      healthy_devs+=("$dev")
      healthy_cons+=("$con")
    else
      blocked_devs+=("$dev")
      blocked_cons+=("$con")
    fi
  done < <(nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device status 2>/dev/null)

  local changed=0
  if [ ${#healthy_cons[@]} -gt 0 ]; then
    NO_NET_TICKS=0
    local i
    for i in "${!healthy_cons[@]}"; do
      local hd="${healthy_devs[$i]}" hc="${healthy_cons[$i]}"
      local cur_m
      cur_m=$(nmcli -g ipv4.route-metric connection show "$hc" 2>/dev/null | tr -d ' ')
      if [ "$cur_m" != "150" ]; then
        nmcli connection modify "$hc" ipv4.route-metric 150 ipv4.dns-priority -50 connection.autoconnect-priority 50 >/dev/null 2>&1 || true
        nmcli device reapply "$hd" >/dev/null 2>&1 || true
        event route-prefer "Preferred healthy Wi-Fi $hc on $hd (metric 150)"
        changed=1
      fi
      # Record healthy SSID as last-wifi
      local ssid
      ssid=$(nmcli -g 802-11-wireless.ssid connection show "$hc" 2>/dev/null)
      [ -n "$ssid" ] && echo "$ssid" > /var/lib/pearlos/last-wifi
    done

    # Deprioritize AND drop any blocked Wi-Fi connections so they cannot hijack routes or DNS
    for i in "${!blocked_cons[@]}"; do
      local bd="${blocked_devs[$i]}" bc="${blocked_cons[$i]}"
      nmcli connection modify "$bc" ipv4.route-metric 900 ipv4.dns-priority 500 connection.autoconnect-priority -10 >/dev/null 2>&1 || true
      nmcli connection down id "$bc" >/dev/null 2>&1 || true
      event wifi-blocked-drop "Dropped blocked/no-internet Wi-Fi $bc on $bd (healthy link available)"
      changed=1
    done

    if [ "$changed" = 1 ]; then
      # Flush resolved cache and nudge miner + reporter onto the healthy route
      resolvectl flush-caches >/dev/null 2>&1 || true
      systemctl --no-block restart pearl-report.service >/dev/null 2>&1 || true
    fi
    return 0
  fi

  # No healthy Wi-Fi connection found
  if [ ${#blocked_cons[@]} -gt 0 ]; then
    NO_NET_TICKS=$((NO_NET_TICKS + 1))
    local i
    for i in "${!blocked_cons[@]}"; do
      local bc="${blocked_cons[$i]}"
      nmcli connection modify "$bc" ipv4.route-metric 900 connection.autoconnect-priority -10 >/dev/null 2>&1 || true
    done
    if [ "$NO_NET_TICKS" -ge 2 ]; then
      event wifi-no-internet "Connected Wi-Fi (${blocked_cons[*]}) has no internet/pool access; cycling saved profiles"
      cycle_saved_wifi "${blocked_cons[0]}" || true
      NO_NET_TICKS=0
    fi
    return 1
  fi

  # No Wi-Fi connected at all
  NO_NET_TICKS=$((NO_NET_TICKS + 1))
  if [ "$NO_NET_TICKS" -ge 2 ]; then
    cycle_saved_wifi "" || true
    NO_NET_TICKS=0
  fi
  return 1
}

load_conf
apply_failover_once() {
  [ -f /var/lib/pearlos/failover-applied ] && return 0
  if [ -f /run/pearl/miner-args ] && ! grep -q 'pearl-ca2.luckypool.io\|lproute.com' /run/pearl/miner-args 2>/dev/null \
     && grep -q 'luckypool.io' /run/pearl/miner-args 2>/dev/null && [ ! -f /var/lib/pearlos/failover-applied ]; then
    if [ "$(cfg_default POOL_AUTO_BACKUPS yes)" != no ]; then
      event failover "Restarting miner once to enable LuckyPool failover pools"
      systemctl --no-block restart pearl-miner.service && touch /var/lib/pearlos/failover-applied
    fi
  fi
}

PROFILE=$(cfg_default RIG_PROFILE portable | tr 'A-Z' 'a-z')
ensure_resolv_ok
ensure_powersave_off
event netwatch-start "network watchdog started"

NO_NET_TICKS=0; last_pool=""; pool_down_at=0; tick=0
while true; do
  tick=$((tick+1))
  load_conf
  ensure_resolv_ok
  apply_failover_once
  [ $((tick % 20)) -eq 0 ] && ensure_powersave_off
  [ $((tick % 8)) -eq 2 ] && [ -x /usr/local/sbin/pearl-diag.sh ] && /usr/local/sbin/pearl-diag.sh >/dev/null 2>&1 || true
  now=$(date +%s)

  if [ "$PROFILE" != home-rig ] && ! eth_up; then
    manage_wifi_routing || true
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
          hint=$(grep -aiE 'pool|connect|disconnect|socket|timeout' /var/log/pearl/srbminer.log 2>/dev/null | tail -n 2 | tr '\n' ' ' | cut -c1-200)
          event pool-down "Pool disconnected ($pp)${hint:+ | miner: $hint}"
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
