#!/bin/bash
# pearl-bootorder: keep the "PearlOS" UEFI boot entry (this USB's ESP, \EFI\BOOT\BOOTX64.EFI)
# first in BootOrder, with Windows Boot Manager second. Idempotent; removes duplicates.
# Silently does nothing on BIOS boots or when efivars/efibootmgr are unavailable.
[ -d /sys/firmware/efi/efivars ] || exit 0
if ! command -v efibootmgr >/dev/null 2>&1; then
  # Rigs updated over the network from an older image may not have efibootmgr yet: install it once.
  timeout 180 apt-get install -y -q efibootmgr >/dev/null 2>&1 || exit 0
  command -v efibootmgr >/dev/null 2>&1 || exit 0
fi
timeout 10 efibootmgr >/dev/null 2>&1 || exit 0

# Find the ESP (partition labelled PEARLOS) of the disk this system booted from.
ROOTSRC=$(findmnt -n -o SOURCE / 2>/dev/null)
PK=$(lsblk -no PKNAME "$ROOTSRC" 2>/dev/null | head -1)
ESP=""
for p in $(lsblk -lnpo NAME,PARTLABEL "${PK:+/dev/$PK}" 2>/dev/null | awk '$2=="PEARLOS"{print $1}'); do ESP=$p; break; done
[ -n "$ESP" ] || ESP=$(blkid -L PEARLOS 2>/dev/null)
[ -n "$ESP" ] || exit 0
PARTUUID=$(blkid -s PARTUUID -o value "$ESP" 2>/dev/null | tr 'A-Z' 'a-z')
DISK=$(lsblk -no PKNAME "$ESP" | head -1)
PARTN=$(lsblk -no PARTN "$ESP" 2>/dev/null | head -1)
[ -n "$PARTN" ] || PARTN=$(cat "/sys/class/block/$(basename "$ESP")/partition" 2>/dev/null)
[ -n "$DISK" ] && [ -n "$PARTN" ] || exit 0

OUT=$(timeout 10 efibootmgr -v 2>/dev/null) || exit 0
# PearlOS entries that point at this ESP (match PARTUUID in the device path)
mapfile -t MINE < <(printf '%s\n' "$OUT" | awk -v pu="$PARTUUID" 'tolower($0) ~ /^boot[0-9a-f][0-9a-f][0-9a-f][0-9a-f]\*?[[:space:]]+pearlos/ && index(tolower($0), pu) {print substr($1,5,4)}')
# PearlOS entries pointing elsewhere (old sticks) are left alone unless duplicated by label only
if [ ${#MINE[@]} -eq 0 ]; then
  timeout 15 efibootmgr -c -d "/dev/$DISK" -p "$PARTN" -L PearlOS -l '\EFI\BOOT\BOOTX64.EFI' >/dev/null 2>&1
  OUT=$(timeout 10 efibootmgr -v 2>/dev/null) || exit 0
  mapfile -t MINE < <(printf '%s\n' "$OUT" | awk -v pu="$PARTUUID" 'tolower($0) ~ /^boot[0-9a-f][0-9a-f][0-9a-f][0-9a-f]\*?[[:space:]]+pearlos/ && index(tolower($0), pu) {print substr($1,5,4)}')
  [ ${#MINE[@]} -gt 0 ] || exit 0
fi
KEEP=${MINE[0]}
for b in "${MINE[@]:1}"; do
  timeout 10 efibootmgr -b "$b" -B >/dev/null 2>&1
done
OUT=$(timeout 10 efibootmgr 2>/dev/null) || exit 0
ORDER=$(printf '%s\n' "$OUT" | awk -F': ' '/^BootOrder:/{print $2}')
WIN=$(printf '%s\n' "$OUT" | awk 'tolower($0) ~ /^boot[0-9a-f][0-9a-f][0-9a-f][0-9a-f]\*?[[:space:]]+windows boot manager/ {print substr($1,5,4); exit}')
NEW="$KEEP"
[ -n "$WIN" ] && [ "$WIN" != "$KEEP" ] && NEW="$NEW,$WIN"
IFS=',' read -r -a CUR <<< "$ORDER"
for b in "${CUR[@]}"; do
  b=$(echo "$b" | tr -d ' ')
  [ -n "$b" ] || continue
  case ",$NEW," in *",$b,"*) continue;; esac
  # drop removed duplicates
  skip=0; for d in "${MINE[@]:1}"; do [ "$d" = "$b" ] && skip=1; done
  [ $skip = 1 ] && continue
  NEW="$NEW,$b"
done
if [ "$NEW" != "$ORDER" ]; then
  timeout 10 efibootmgr -o "$NEW" >/dev/null 2>&1
  logger -t pearl "UEFI boot order set to $NEW (PearlOS first)"
fi
exit 0
