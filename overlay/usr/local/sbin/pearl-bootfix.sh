#!/bin/bash
# pearl-bootfix: make the home rigs boot VaporwaveOS by default, whichever disk the firmware picks.
# Idempotent. Does not reboot and does not touch the miner.
# Only acts on WORKER_NAME Top_Rig / Top-Rig (legacy BIOS) and BOTTOM_RIG (UEFI).
# Status: /run/pearl/boot-check.json and /var/log/pearl/bootfix.log
set -u
LOG=/var/log/pearl/bootfix.log
OUT=/run/pearl/boot-check.json
mkdir -p /var/log/pearl /run/pearl /var/lib/pearlos
log() { echo "$(date '+%F %T') $*" >> "$LOG"; logger -t pearl-bootfix "$*" 2>/dev/null || true; }

conf_get() {
  local key="$1" path=""
  path=$(/usr/local/sbin/pearl-config-path 2>/dev/null || true)
  [ -n "$path" ] && [ -f "$path" ] || path=/etc/pearl/pearl.conf
  sed -n "s/^[[:space:]]*${key}[[:space:]]*=[[:space:]]*//p" "$path" 2>/dev/null | tail -1 | tr -d '\r' | sed 's/^["'\'']//; s/["'\'']$//'
}

WORKER=$(conf_get WORKER_NAME)
HOST=$(hostname 2>/dev/null || true)
ROLE=other
case "$WORKER" in
  Top_Rig|Top-Rig|TOP_RIG) ROLE=top ;;
  BOTTOM_RIG|Bottom_Rig|bottom_rig) ROLE=bottom ;;
esac
if [ "$ROLE" = other ]; then
  case "$HOST" in
    Top-Rig|Top_Rig|TOP-RIG) ROLE=top ;;
    BOTTOM-RIG|BOTTOM_RIG) ROLE=bottom ;;
  esac
fi

json_escape() { python3 -c 'import json,sys; print(json.dumps(sys.stdin.read().strip()))'; }

write_status() {
  local fw="$1" localdef="$2" hivedef="$3" order="$4" note="$5"
  python3 - "$fw" "$localdef" "$hivedef" "$order" "$note" "$ROLE" "$WORKER" << 'PY'
import json, sys, time
fw, localdef, hivedef, order, note, role, worker = sys.argv[1:]
d = {
  "at": int(time.time()),
  "role": role,
  "worker": worker,
  "firmware": fw,
  "local_grub_default": localdef,
  "hive_grub_default": hivedef,
  "boot_order": order,
  "note": note,
}
open("/run/pearl/boot-check.json.tmp", "w").write(json.dumps(d))
import os
os.replace("/run/pearl/boot-check.json.tmp", "/run/pearl/boot-check.json")
PY
  log "status role=$ROLE worker=$WORKER firmware=$fw local_default=$localdef hive_default=$hivedef boot_order=$order note=$note"
}

if [ "$ROLE" = other ]; then
  write_status "$( [ -d /sys/firmware/efi/efivars ] && echo uefi || echo legacy )" "unchanged" "unchanged" "unchanged" "not a home rig; boot settings left alone"
  exit 0
fi

grub_default_of() {
  # print saved_entry or next relevant default from a grubenv file
  local env="$1"
  [ -f "$env" ] || { echo missing; return; }
  local saved
  saved=$(grub-editenv "$env" list 2>/dev/null | sed -n 's/^saved_entry=//p' | head -1)
  [ -n "$saved" ] && echo "$saved" || echo unset
}

backup_once() {
  local src="$1" dst="$2"
  if [ -f "$src" ] && [ ! -f "$dst" ]; then
    cp -a "$src" "$dst" && log "backed up $src to $dst"
  fi
}

fix_legacy() {
  local note="" localdef="unknown" hivedef="unknown"
  # 1. This system's own GRUB (NVMe), if present.
  if [ -f /boot/grub/grub.cfg ]; then
    local id
    id=$(awk -F"'" '/^menuentry .PearlOS GNU\/Linux./ {for (i=1;i<=NF;i++) if ($i ~ /^gnulinux-simple-/) {print $i; exit}}' /boot/grub/grub.cfg)
    [ -n "$id" ] || id=$(grep -o "gnulinux-simple-[0-9a-f-]*" /boot/grub/grub.cfg | head -1)
    if [ -n "$id" ] && [ -f /boot/grub/grubenv ]; then
      backup_once /boot/grub/grubenv /var/lib/pearlos/grubenv-local.bak
      local cur
      cur=$(grub_default_of /boot/grub/grubenv)
      if [ "$cur" != "$id" ]; then
        grub-editenv /boot/grub/grubenv set saved_entry="$id" && log "local GRUB saved_entry $cur -> $id"
      fi
      # If GRUB_DEFAULT is a fixed entry rather than saved, point it at VaporwaveOS and refresh cfg only if needed.
      if [ -f /etc/default/grub ] && grep -q '^GRUB_DEFAULT=' /etc/default/grub && ! grep -q '^GRUB_DEFAULT=saved' /etc/default/grub; then
        backup_once /etc/default/grub /var/lib/pearlos/grub-default-local.bak
        sed -i 's/^GRUB_DEFAULT=.*/GRUB_DEFAULT=saved/' /etc/default/grub
        log "local /etc/default/grub GRUB_DEFAULT set to saved"
      fi
      localdef=$(grub_default_of /boot/grub/grubenv)
    else
      localdef="no-pearlos-entry"
      note="local GRUB has no VaporwaveOS menu id"
    fi
  else
    localdef="no-local-grub"
  fi

  # 2. Hive USB GRUB environment.
  local hive_dev="" hive_mnt=/mnt/pearl-hive-boot
  local rootpk
  rootpk=$(lsblk -no PKNAME "$(findmnt -n -o SOURCE /)" 2>/dev/null | head -1)
  for p in $(lsblk -lnpo NAME,TYPE | awk '$2=="part"{print $1}'); do
    local pk
    pk=$(lsblk -no PKNAME "$p" 2>/dev/null | head -1)
    [ -n "$rootpk" ] && [ "$pk" = "$rootpk" ] && continue
    local fstype
    fstype=$(blkid -s TYPE -o value "$p" 2>/dev/null || true)
    [ "$fstype" = ext4 ] || continue
    mkdir -p "$hive_mnt"
    if mount -o ro "$p" "$hive_mnt" 2>/dev/null; then
      if [ -f "$hive_mnt/boot/grub/grubenv" ] && [ -f "$hive_mnt/boot/grub/grub.cfg" ] && grep -q "Hive OS" "$hive_mnt/boot/grub/grub.cfg"; then
        hive_dev=$p
        umount "$hive_mnt"
        break
      fi
      umount "$hive_mnt"
    fi
  done
  if [ -z "$hive_dev" ]; then
    hivedef="hive-partition-not-found"
    note="${note:+$note; }Hive USB boot partition not found"
  else
    mkdir -p "$hive_mnt"
    if mount "$hive_dev" "$hive_mnt"; then
      local env="$hive_mnt/boot/grub/grubenv"
      local cfg="$hive_mnt/boot/grub/grub.cfg"
      backup_once "$env" /var/lib/pearlos/grubenv-hive.bak
      if grep -q "pearlos-oneshot" "$cfg"; then
        local cur
        cur=$(grub_default_of "$env")
        if [ "$cur" != pearlos-oneshot ]; then
          grub-editenv "$env" set saved_entry=pearlos-oneshot && log "Hive GRUB saved_entry $cur -> pearlos-oneshot on $hive_dev"
        fi
        # clear a leftover one-shot so it cannot override the saved default toward something else
        if grub-editenv "$env" list 2>/dev/null | grep -q '^next_entry='; then
          grub-editenv "$env" unset next_entry || true
          log "cleared Hive GRUB next_entry"
        fi
        local defgrub="$hive_mnt/etc/default/grub"
        if [ -f "$defgrub" ] && grep -q '^GRUB_DEFAULT=' "$defgrub" && ! grep -q '^GRUB_DEFAULT=saved' "$defgrub"; then
          backup_once "$defgrub" /var/lib/pearlos/grub-default-hive.bak
          sed -i 's/^GRUB_DEFAULT=.*/GRUB_DEFAULT=saved/' "$defgrub"
          log "Hive GRUB_DEFAULT set to saved"
        fi
        hivedef=$(grub_default_of "$env")
      else
        hivedef="pearlos-oneshot-missing"
        note="${note:+$note; }Hive GRUB has no pearlos-oneshot entry"
      fi
      sync
      umount "$hive_mnt"
    else
      hivedef="hive-mount-failed"
    fi
  fi
  write_status legacy "$localdef" "$hivedef" "legacy-bios" "${note:-ok}"
}

fix_uefi() {
  local note="" order="unknown"
  if ! command -v efibootmgr >/dev/null 2>&1; then
    timeout 180 apt-get install -y -q efibootmgr >/dev/null 2>&1 || true
  fi
  if ! command -v efibootmgr >/dev/null 2>&1; then
    write_status uefi "n/a" "n/a" "efibootmgr-missing" "cannot read UEFI boot order"
    return
  fi
  local rootpk esp partuuid
  rootpk=$(lsblk -no PKNAME "$(findmnt -n -o SOURCE /)" 2>/dev/null | head -1)
  esp=""
  for p in $(lsblk -lnpo NAME,PARTLABEL "${rootpk:+/dev/$rootpk}" 2>/dev/null | awk '$2=="PEARLOS"{print $1}'); do esp=$p; break; done
  [ -n "$esp" ] || esp=$(blkid -L PEARLOS 2>/dev/null || true)
  partuuid=$(blkid -s PARTUUID -o value "$esp" 2>/dev/null | tr 'A-Z' 'a-z')
  local out
  out=$(timeout 10 efibootmgr -v 2>/dev/null) || { write_status uefi n/a n/a unreadable "efibootmgr failed"; return; }
  # VaporwaveOS entries on this NVMe ESP: label PearlOS or UEFI OS, device path contains the ESP PARTUUID.
  local pearl hive rest
  pearl=$(printf '%s\n' "$out" | awk -v pu="$partuuid" '
    /^Boot[0-9A-Fa-f]{4}/ {
      line=tolower($0)
      if (pu != "" && index(line, pu) && (index(line, "pearlos") || index(line, "uefi os"))) print substr($1,5,4)
    }')
  hive=$(printf '%s\n' "$out" | awk '
    /^Boot[0-9A-Fa-f]{4}/ {
      line=tolower($0)
      if (index(line, "usb") && (index(line, "785664ca-9887-4708-8c21-acc461b8fc9b") || index(line, "samsung flash") || index(line, "sandisk"))) print substr($1,5,4)
    }')
  local cur
  cur=$(printf '%s\n' "$out" | awk -F': ' '/^BootOrder:/{print $2}')
  local new=""
  add() { case ",$new," in *",$1,"*) ;; *) new="${new:+$new,}$1";; esac; }
  local b
  for b in $pearl; do add "$b"; done
  for b in $hive; do add "$b"; done
  IFS=',' read -r -a CUR <<< "$cur"
  for b in "${CUR[@]}"; do
    b=$(echo "$b" | tr -d ' ')
    [ -n "$b" ] || continue
    add "$b"
  done
  if [ -z "$pearl" ]; then
    note="no VaporwaveOS NVMe boot entry found"
    order="$cur"
  else
    if [ "$new" != "$cur" ]; then
      timeout 10 efibootmgr -o "$new" >/dev/null 2>&1 && log "BootOrder $cur -> $new"
    fi
    order=$(timeout 10 efibootmgr 2>/dev/null | awk -F': ' '/^BootOrder:/{print $2}')
    note=ok
  fi
  # Keep bootorder unit from fighting this order: it is replaced by the fixed script.
  write_status uefi "n/a" "n/a" "$order" "$note"
}

if [ -d /sys/firmware/efi/efivars ]; then
  fix_uefi
else
  fix_legacy
fi

# Run again on every boot.
if [ -f /etc/systemd/system/pearl-bootfix.service ]; then
  systemctl enable pearl-bootfix.service >/dev/null 2>&1 || true
fi
exit 0
