#!/bin/bash
# Apply NVIDIA power limits and locked clocks from pearl.conf with nvidia-smi.
# Clock offsets (HiveOS core_clock) are applied by SRBMiner (--gpu-coffset), see pearl-miner-start.sh.
. /usr/local/sbin/pearl-common.sh
load_conf
command -v nvidia-smi >/dev/null || { log "nvidia-smi not found, skipping OC"; exit 0; }
nvidia-smi -pm 1 >/dev/null 2>&1 || true

N=$(gpu_count)
if ! [ "${N:-0}" -gt 0 ] 2>/dev/null; then log "no NVIDIA GPUs detected, skipping OC"; exit 0; fi

PROFILE=$(cfg_default PROFILE auto)
PL=$(cfg POWER_LIMIT); LC=$(cfg LOCK_CORE_CLOCK); LM=$(cfg LOCK_MEM_CLOCK)

if [ "$PROFILE" = auto ]; then
  names=$(gpu_names)
  if [ -n "$names" ] && ! grep -vq "4090" <<<"$names"; then
    [ -z "$PL" ] && PL=400; [ -z "$LC" ] && LC=2505
    log "PROFILE=auto: RTX 4090 detected, using HiveOS 3DBRICK settings"
  else
    [ -z "$PL" ] && PL=180; [ -z "$LC" ] && LC=1560; [ -z "$LM" ] && LM=5001
    log "PROFILE=auto: using HiveOS Top Rig settings for RTX 30 rig"
  fi
elif [ "$PROFILE" = bottom ]; then
  [ -z "$PL" ] && PL=140,160,160,160,160,160; [ -z "$LC" ] && LC=1560; [ -z "$LM" ] && LM=5001
elif [ "$PROFILE" = none ]; then
  log "PROFILE=none: not applying overclocks"; exit 0
fi

nth() { # nth LIST INDEX -> value (single value = all; empty = none)
  local list="$1" i="$2"
  [ -z "$list" ] && return
  if [[ "$list" != *,* ]]; then echo "$list"; return; fi
  echo "$list" | cut -d, -f$((i+1))
}

for ((i=0; i<N; i++)); do
  v=$(nth "$PL" $i)
  if [ -n "$v" ] && [ "$v" != 0 ]; then
    if nvidia-smi -i $i -pl "$v" >/dev/null 2>&1; then echo "GPU $i power limit ${v}W"; else echo "GPU $i power limit ${v}W FAILED"; fi
  fi
  v=$(nth "$LC" $i)
  if [ -n "$v" ] && [ "$v" != 0 ]; then
    if nvidia-smi -i $i -lgc "$v" >/dev/null 2>&1; then echo "GPU $i locked core ${v}MHz"; else echo "GPU $i lock core ${v} FAILED"; fi
  fi
  v=$(nth "$LM" $i)
  if [ -n "$v" ] && [ "$v" != 0 ]; then
    if nvidia-smi -i $i -lmc "$v" >/dev/null 2>&1; then echo "GPU $i locked mem ${v}MHz"; else echo "GPU $i lock mem ${v} FAILED"; fi
  fi
done

nvidia-smi --query-gpu=index,name,power.limit,clocks.max.gr --format=csv 2>/dev/null || true
exit 0
