#!/bin/bash
# Build the SRBMiner-MULTI command line from pearl.conf and exec the miner.
. /usr/local/sbin/pearl-common.sh
load_conf

# wait for network (wired or Wi-Fi), up to NET_WAIT_SECONDS (default 180)
WAIT=$(cfg_default NET_WAIT_SECONDS 180)
for i in $(seq 1 "$WAIT"); do
  ip route show default 2>/dev/null | grep -q default && break
  sleep 1
done
ip route show default 2>/dev/null | grep -q default || log "no network connection yet, starting miner anyway"
log "using config $PEARL_CONF"

WORKER_BASE=$(cfg WORKER_NAME); [ -z "$WORKER_BASE" ] && WORKER_BASE=$(hostname)
SHEET_MINER_VERSION=""; SHEET_POOL=""; SHEET_POOL_BACKUP=""; SHEET_WALLET=""
SHEET_ALGO=""; SHEET_PASSWORD=""; SHEET_TLS=""; SHEET_EXTRA_ARGS=""; SHEET_WORKER=""
if [ -x /usr/local/sbin/pearl-miner-version.py ]; then
  eval "$(/usr/local/sbin/pearl-miner-version.py --print-env "$WORKER_BASE" 2>/dev/null || true)"
fi
VER="${SHEET_MINER_VERSION:-$(cfg_default SRBMINER_VERSION 4.0.1)}"
MD5=$(cfg SRBMINER_MD5)
VTAG=${VER//./-}
DIR=/opt/pearl/srbminer/SRBMiner-Multi-${VTAG}
BIN=$DIR/SRBMiner-MULTI

if [ ! -x "$BIN" ]; then
  log "SRBMiner $VER not installed, downloading"
  mkdir -p /opt/pearl/srbminer
  TGZ=/opt/pearl/srbminer/SRBMiner-Multi-${VTAG}-Linux.tar.gz
  for try in 1 2 3 4 5; do
    curl -fsSL --retry 3 -o "$TGZ" "https://github.com/doktor83/SRBMiner-Multi/releases/download/${VER}/SRBMiner-Multi-${VTAG}-Linux.tar.gz" && break
    sleep 15
  done
  if [ -n "$MD5" ] && ! echo "$MD5  $TGZ" | md5sum -c --quiet; then
    log "MD5 mismatch for SRBMiner $VER download"; exit 1
  fi
  tar xzf "$TGZ" -C /opt/pearl/srbminer || { log "extract failed"; exit 1; }
fi
[ -x "$BIN" ] || { log "miner binary missing: $BIN"; exit 1; }

WALLET=$(cfg WALLET); POOL=$(cfg POOL); BACKUP=$(cfg POOL_BACKUP)
WORKER=$(cfg WORKER_NAME); [ -z "$WORKER" ] && WORKER=$(hostname)
PASS=$(cfg_default PASSWORD x); TLS=$(cfg_default TLS false)
ALGO=$(cfg_default ALGO pearlhash); EXTRA=$(cfg EXTRA_ARGS)

if [ -z "$WALLET" ] || [[ "$WALLET" == CHANGE* ]]; then
  log "WALLET is not set in $PEARL_CONF - not starting miner"; sleep 30; exit 1
fi

/usr/local/sbin/pearl-oc.sh || true

ARGS=(--disable-cpu --algorithm-gpu "$ALGO" --pool "$POOL" --wallet "$WALLET" --worker "$WORKER" --password "$PASS" --tls "$TLS"
      --api-enable --api-port 21550 --api-rig-name "$WORKER" --log-file /var/log/pearl/srbminer.log)
# Failover pools: SRBMiner switches to the next --pool if the current one fails.
# POOL_BACKUP, POOL_BACKUP2..POOL_BACKUP5 in pearl.conf (or extra pools in the active sheet).
# POOL_AUTO_BACKUPS=no disables the built-in LuckyPool Pearl backups.
BACKUPS=()
add_backup() {
  local b="$1" x
  [ -n "$b" ] || return 0
  [ "$b" = "$POOL" ] && return 0
  for x in "${BACKUPS[@]}"; do [ "$x" = "$b" ] && return 0; done
  BACKUPS+=("$b")
}
add_backup "$BACKUP"
for i in 2 3 4 5; do add_backup "$(cfg POOL_BACKUP$i)"; done
if [ -n "${SHEET_POOLS_EXTRA:-}" ]; then
  IFS=',' read -r -a _sp <<< "$SHEET_POOLS_EXTRA"
  for b in "${_sp[@]}"; do add_backup "$b"; done
fi
if [ "$(cfg_default POOL_AUTO_BACKUPS yes)" != no ] && [[ "$POOL" == *luckypool.io* || "$POOL" == *lproute.com* ]] && [ "$ALGO" = pearlhash ]; then
  PPORT="${POOL##*:}"; [[ "$PPORT" =~ ^[0-9]+$ ]] || PPORT=3360
  PHOST="${POOL%%:*}"; PHOST="${PHOST#*://}"
  # Same region first (Canada), then US West/Central, then the lproute mirror (for networks that block mining traffic).
  for h in pearl-ca2.luckypool.io pearl-us-west.luckypool.io pearl-us-central.luckypool.io; do
    [ "$h" = "$PHOST" ] || add_backup "$h:$PPORT"
  done
  add_backup "pearl-ca1.lproute.com:$PPORT"
fi
POOL_LIST="$POOL"
TLS_LIST="$TLS"
TLS_MIXED=0
for b in "${BACKUPS[@]}"; do
  BTLS="$TLS"
  case "$b" in *tls://*|*ssl://*) BTLS=true; b="${b#*://}";; esac
  POOL_LIST="$POOL_LIST,$b"
  TLS_LIST="$TLS_LIST,$BTLS"
  [ "$BTLS" = "$TLS" ] || TLS_MIXED=1
done
# SRBMiner 4.x treats each repeated --pool as another algorithm. Failover pools
# for one algorithm must be a single comma-separated --pool list.
if [ ${#BACKUPS[@]} -gt 0 ]; then
  USE_TLS="$TLS"
  [ "$TLS_MIXED" = 1 ] && USE_TLS="$TLS_LIST"
  ARGS=(--disable-cpu --algorithm-gpu "$ALGO" --pool "$POOL_LIST" --wallet "$WALLET" --worker "$WORKER" --password "$PASS" --tls "$USE_TLS"
        --api-enable --api-port 21550 --api-rig-name "$WORKER" --log-file /var/log/pearl/srbminer.log)
fi

[ ${#BACKUPS[@]} -gt 0 ] && ARGS+=(--give-up-limit "$(cfg_default POOL_GIVE_UP_LIMIT 3)" --main-pool-reconnect "$(cfg_default POOL_MAIN_RECONNECT 10)")
[ ${#BACKUPS[@]} -gt 0 ] && log "failover pools: ${BACKUPS[*]}"

# Offsets (HiveOS "core_clock" is a signed offset) are applied by the miner.
OC_PROFILE=""; OC_CORE_OFFSET=""; OC_MEM_OFFSET=""
if [ -x /usr/local/sbin/pearl-safety.py ]; then
  eval "$(/usr/local/sbin/pearl-safety.py --print-oc-env 2>/dev/null || true)"
fi
PROFILE="${OC_PROFILE:-$(cfg_default PROFILE auto)}"
CO="${OC_CORE_OFFSET:-$(cfg CORE_OFFSET)}"
MO="${OC_MEM_OFFSET:-$(cfg MEM_OFFSET)}"
FAN=$(cfg FAN)
if [ -z "$CO" ]; then
  case "$PROFILE" in
    auto) names=$(gpu_names); if [ -n "$names" ] && ! grep -vq 4090 <<<"$names"; then CO=250; else CO=150; fi ;;
    bottom) CO=150 ;;
  esac
fi
if [ "$PROFILE" = none ]; then CO=""; MO=""; FAN=""; fi
N=$(gpu_count)
if [ "${N:-0}" -gt 0 ] 2>/dev/null; then
  ids=$(seq -s, 0 $((N-1)))
  useid=0
  for l in "$CO" "$MO" "$FAN"; do [[ "$l" == *,* ]] && useid=1; done
  [ $useid = 1 ] && ARGS+=(--gpu-id "$ids")
  [ -n "$CO" ] && ARGS+=(--gpu-coffset "$CO")
  [ -n "$MO" ] && ARGS+=(--gpu-moffset "$MO")
  # The pearl-fan service owns the fans in every FAN_MODE (manual applies FAN= itself),
  # so SRBMiner is never given --gpu-fan and cannot fight it.
  if [ -n "$FAN" ]; then
    log "FAN=$FAN is applied by pearl-fan in FAN_MODE=manual"
  fi
fi

# shellcheck disable=SC2206
[ -n "$EXTRA" ] && ARGS+=($EXTRA)

mkdir -p /var/log/pearl
echo "$(date '+%F %T') starting: $BIN ${ARGS[*]}" >> /var/log/pearl/pearl.log
printf '%s\n' "${ARGS[*]}" > "$PEARL_STATE/miner-args"
cd "$DIR" || exit 1
export CUDA_DEVICE_ORDER=PCI_BUS_ID
exec "$BIN" "${ARGS[@]}"
