#!/bin/bash
# pearl-os-switch: set one-time UEFI BootNext to Windows Boot Manager and reboot cleanly.
set -euo pipefail

TARGET="${1:-pearlos-windows}"
if [ "$TARGET" != "pearlos-windows" ] && [ "$TARGET" != "windows" ]; then
  echo "unsupported target: $TARGET (expected pearlos-windows)" >&2
  exit 2
fi

if [ ! -d /sys/firmware/efi/efivars ]; then
  echo "UEFI efivars not available (BIOS boot or VM without EFI)" >&2
  exit 1
fi
if ! command -v efibootmgr >/dev/null 2>&1; then
  echo "efibootmgr not installed" >&2
  exit 1
fi

OUT=$(timeout 10 efibootmgr 2>/dev/null || true)
WIN=$(printf '%s\n' "$OUT" | awk 'tolower($0) ~ /^boot[0-9a-f][0-9a-f][0-9a-f][0-9a-f]\*?[[:space:]]+windows boot manager/ {print substr($1,5,4); exit}')
if [ -z "$WIN" ]; then
  echo "Windows Boot Manager entry not found in UEFI firmware" >&2
  exit 1
fi

timeout 10 efibootmgr -n "$WIN" >/dev/null
logger -t pearl "OS switch: BootNext set to Windows Boot Manager (Boot${WIN}), rebooting in 2s"
echo "BootNext set to Windows Boot Manager (Boot${WIN}); rebooting"

if [ "${PEARL_OS_SWITCH_DRY_RUN:-0}" = "1" ]; then
  exit 0
fi

# Detached delayed reboot so HTTP response returns cleanly to dashboard first
nohup sh -c 'sleep 2 && systemctl reboot' >/dev/null 2>&1 </dev/null &
exit 0
