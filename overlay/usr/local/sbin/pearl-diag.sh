#!/bin/bash
# Write redacted boot & network diagnostics to pearl-diag.txt on the PEARLOS FAT partition
# so failures can be inspected directly from Windows.
. /usr/local/sbin/pearl-common.sh

find_fat_mp() {
  local dev mp
  dev=$(blkid -L PEARLOS 2>/dev/null || true)
  [ -n "$dev" ] || return 1
  mp=$(findmnt -n -o TARGET "$dev" 2>/dev/null | head -1)
  if [ -z "$mp" ]; then
    mkdir -p /boot/pearlcfg
    mount -o uid=0,fmask=0177,dmask=0077 "$dev" /boot/pearlcfg 2>/dev/null && mp=/boot/pearlcfg
  fi
  [ -n "$mp" ] && echo "$mp"
}

redact() {
  sed -E     -e 's/([A-Za-z0-9_]*(PASS|PASSWORD|TOKEN|SECRET|KEY|PSK)[A-Za-z0-9_]*[[:space:]]*[:=][[:space:]]*).*/\1[REDACTED]/Ig'     -e 's/(Authorization:[[:space:]]*Bearer[[:space:]]+)[^[:space:]]+/\1[REDACTED]/Ig'
}

MP=$(find_fat_mp || true)
[ -n "$MP" ] || exit 0
OUT="$MP/pearl-diag.txt"
TMP="/run/pearl-diag.tmp"

{
  echo "=== PearlOS Diagnostics ($(date -Is 2>/dev/null || date)) ==="
  echo "Version: $(cat /etc/pearl/version 2>/dev/null || echo unknown)"
  echo "Uptime:  $(uptime 2>/dev/null || true)"
  echo ""
  echo "=== /etc/resolv.conf ==="
  ls -la /etc/resolv.conf 2>&1 || true
  cat /etc/resolv.conf 2>&1 || true
  echo ""
  echo "=== ip route ==="
  ip route show 2>&1 || true
  echo ""
  echo "=== nmcli device status ==="
  nmcli -f DEVICE,TYPE,STATE,CONNECTION device status 2>&1 || true
  echo ""
  echo "=== pearl services ==="
  systemctl is-active pearl-boot pearl-netwatch pearl-miner pearl-report pearl-status systemd-resolved NetworkManager 2>&1 || true
  echo ""
  echo "=== net-events.log (tail 30) ==="
  tail -n 30 /var/log/pearl/net-events.log 2>/dev/null || echo "(none)"
  echo ""
  echo "=== srbminer.log (tail 40) ==="
  tail -n 40 /var/log/pearl/srbminer.log 2>/dev/null || echo "(none)"
  echo ""
  echo "=== journalctl -u pearl-* (tail 60) ==="
  journalctl -u 'pearl-*' -n 60 --no-pager 2>/dev/null || echo "(unavailable)"
} | redact > "$TMP" 2>&1

cp "$TMP" "$OUT" 2>/dev/null && sync 2>/dev/null || true
rm -f "$TMP"
exit 0
