#!/bin/bash
# Apply NVIDIA power limits and locked clocks from effective OC (runtime override or pearl.conf)
# while enforcing HARD_MAX_POWER from pearl.conf.
. /usr/local/sbin/pearl-common.sh
load_conf
command -v nvidia-smi >/dev/null || { log "nvidia-smi not found, skipping OC"; exit 0; }
nvidia-smi -pm 1 >/dev/null 2>&1 || true

N=$(gpu_count)
if ! [ "${N:-0}" -gt 0 ] 2>/dev/null; then log "no NVIDIA GPUs detected, skipping OC"; exit 0; fi

# Load runtime OC overrides + hard limits from pearl-safety.py when available
OC_PROFILE=""; OC_POWER_LIMIT=""; OC_LOCK_CORE_CLOCK=""; OC_LOCK_MEM_CLOCK=""
HARD_MAX_POWER=$(cfg HARD_MAX_POWER)
if [ -x /usr/local/sbin/pearl-safety.py ]; then
  eval "$(/usr/local/sbin/pearl-safety.py --print-oc-env 2>/dev/null || true)"
fi

PROFILE="${OC_PROFILE:-$(cfg_default PROFILE auto)}"
PL="${OC_POWER_LIMIT:-$(cfg POWER_LIMIT)}"
LC="${OC_LOCK_CORE_CLOCK:-$(cfg LOCK_CORE_CLOCK)}"
LM="${OC_LOCK_MEM_CLOCK:-$(cfg LOCK_MEM_CLOCK)}"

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
    cap=$(nth "$HARD_MAX_POWER" $i)
    if [ -n "$cap" ] && [ "$cap" -gt 0 ] 2>/dev/null && [ "$v" -gt "$cap" ] 2>/dev/null; then
      log "GPU $i power limit ${v}W clamped to HARD_MAX_POWER ${cap}W"
      v="$cap"
    fi
    if nvidia-smi -i $i -pl "$v" >/dev/null 2>&1; then echo "GPU $i power limit ${v}W"; else echo "GPU $i power limit ${v}W FAILED"; fi
  fi
  v=$(nth "$LC" $i)
  if [ "$v" = 0 ]; then
    if nvidia-smi -i $i -rgc >/dev/null 2>&1; then echo "GPU $i core unlocked"; else echo "GPU $i core unlock FAILED"; fi
  elif [ -n "$v" ]; then
    if nvidia-smi -i $i -lgc "$v" >/dev/null 2>&1; then echo "GPU $i locked core ${v}MHz"; else echo "GPU $i lock core ${v} FAILED"; fi
  fi
  v=$(nth "$LM" $i)
  if [ "$v" = 0 ]; then
    if nvidia-smi -i $i -rmc >/dev/null 2>&1; then echo "GPU $i memory unlocked"; else echo "GPU $i memory unlock FAILED"; fi
  elif [ -n "$v" ]; then
    if nvidia-smi -i $i -lmc "$v" >/dev/null 2>&1; then echo "GPU $i locked mem ${v}MHz"; else echo "GPU $i lock mem ${v} FAILED"; fi
  fi
done

nvidia-smi --query-gpu=index,name,power.limit,clocks.max.gr --format=csv 2>/dev/null || true
exit 0
