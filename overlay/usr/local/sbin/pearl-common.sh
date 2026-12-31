#!/bin/bash
# Shared helpers for PearlOS scripts.
PEARL_STATE=/run/pearl
PEARL_PERSIST=/var/lib/pearl
mkdir -p "$PEARL_STATE" "$PEARL_PERSIST" 2>/dev/null

log() { echo "[pearl] $*" >&2; logger -t pearl -- "$*" 2>/dev/null || true; }

# Find config: FAT config partition (PEARLOS) first, then /boot/efi, then /etc/pearl.
pearl_find_config() {
  local dev mp
  dev=$(blkid -L PEARLOS 2>/dev/null || true)
  if [ -n "$dev" ]; then
    mp=$(findmnt -n -o TARGET "$dev" 2>/dev/null | head -1)
    if [ -z "$mp" ]; then
      mkdir -p /boot/pearlcfg
      mount -o uid=0,fmask=0177,dmask=0077 "$dev" /boot/pearlcfg 2>/dev/null && mp=/boot/pearlcfg
    fi
    if [ -n "$mp" ] && [ -f "$mp/pearl.conf" ]; then echo "$mp/pearl.conf"; return; fi
  fi
  if [ -f /boot/efi/pearl.conf ]; then echo /boot/efi/pearl.conf; return; fi
  echo /etc/pearl/pearl.conf
}

# cfg KEY -> value (CRLF safe, quotes stripped)
cfg() {
  local key="$1" file="${PEARL_CONF:-/etc/pearl/pearl.conf}"
  [ -f "$file" ] || return 0
  sed -e 's/\r$//' "$file" | grep -E "^[[:space:]]*${key}[[:space:]]*=" | tail -1 \
    | sed -e "s/^[^=]*=[[:space:]]*//" -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"
}

cfg_default() { local v; v=$(cfg "$1"); if [ -n "$v" ]; then echo "$v"; else echo "$2"; fi; }

load_conf() { PEARL_CONF=$(pearl_find_config); export PEARL_CONF; }

gpu_count() { nvidia-smi -L 2>/dev/null | grep -c '^GPU '; }
gpu_names() { nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null; }
