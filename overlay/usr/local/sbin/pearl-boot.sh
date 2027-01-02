#!/bin/bash
# Early boot: Wi-Fi profiles + SSH password first, then hostname/timezone and optional extras.
# IMPORTANT: never call a blocking `systemctl start/restart` from here. pearl-boot runs
# Before=network-online.target, and other units are ordered After=pearl-boot, so a blocking
# start of those units deadlocks until TimeoutStartSec kills this script (Wi-Fi and the
# SSH password would never be applied). Use `systemctl --no-block` only.
. /usr/local/sbin/pearl-common.sh
load_conf
mkdir -p /var/log/pearl /var/lib/pearlos

# ---- 0. DNS sanity: never stay stuck on a static build-host /etc/resolv.conf ----
fix_resolv_conf() {
  if [ ! -L /etc/resolv.conf ] || grep -qs '198\.18\.0\.53' /etc/resolv.conf 2>/dev/null; then
    if [ -e /run/systemd/resolve/stub-resolv.conf ] || systemctl is-enabled systemd-resolved.service >/dev/null 2>&1 || [ -f /lib/systemd/system/systemd-resolved.service ]; then
      ln -sf /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf
      timeout 10 systemctl --no-block start systemd-resolved.service >/dev/null 2>&1 || true
      log "repaired /etc/resolv.conf -> /run/systemd/resolve/stub-resolv.conf"
    fi
  fi
}
fix_resolv_conf

# ---- 1. essential: Wi-Fi profiles and login password ----
/usr/local/sbin/pearl-wifi.sh || log "Wi-Fi setup failed"
/usr/local/sbin/pearl-security.sh || log "security setup failed"

# ---- 2. hostname / timezone ----
W=$(cfg WORKER_NAME)
if [ -n "$W" ]; then
  H=$(echo "$W" | tr ' _' '--' | tr -cd 'A-Za-z0-9-')
  [ -n "$H" ] && [ "$(hostname)" != "$H" ] && timeout 10 hostnamectl set-hostname "$H" 2>/dev/null
fi
TZ_=$(cfg TIMEZONE); [ -n "$TZ_" ] && [ -f "/usr/share/zoneinfo/$TZ_" ] && ln -sf "/usr/share/zoneinfo/$TZ_" /etc/localtime

# The hardware clock (RTC) is kept in UTC, and Windows is set to read the RTC as
# UTC too (RealTimeIsUniversal=1). If Linux treated the RTC as local time it would
# write local time into the RTC, and Windows would then be off by the UTC offset.
pearl_fix_clock() {
  local tz
  tz=$(cfg TIMEZONE)
  [ -n "$tz" ] || tz=America/Edmonton
  if [ -f "/usr/share/zoneinfo/$tz" ]; then
    ln -sf "/usr/share/zoneinfo/$tz" /etc/localtime
    echo "$tz" > /etc/timezone 2>/dev/null || true
  fi
  # Mark the RTC as UTC before touching it, so hwclock reads it as UTC.
  if [ -f /etc/adjtime ]; then
    grep -qx LOCAL /etc/adjtime && sed -i 's/^LOCAL$/UTC/' /etc/adjtime
  else
    printf '0.0 0 0.0\n0\nUTC\n' > /etc/adjtime
  fi
  if command -v hwclock >/dev/null 2>&1; then
    timeout 10 hwclock --utc --hctosys >/dev/null 2>&1 || true
  fi
  if command -v timedatectl >/dev/null 2>&1; then
    timeout 10 timedatectl set-timezone "$tz" >/dev/null 2>&1 || true
    # --adjust-system-clock: take system time from the RTC instead of writing the RTC.
    timeout 10 timedatectl set-local-rtc 0 --adjust-system-clock >/dev/null 2>&1 || true
    timeout 10 timedatectl set-ntp true >/dev/null 2>&1 || true
  fi
  timeout 10 systemctl enable --now systemd-timesyncd >/dev/null 2>&1 || true
}
pearl_fix_clock


# ---- 3. optional extras (failures here never block Wi-Fi/password above) ----
# Power button: short press = clean poweroff (also covers rigs updated from older images)
if ! grep -qs '^HandlePowerKey=poweroff' /etc/systemd/logind.conf.d/pearl-power.conf; then
  mkdir -p /etc/systemd/logind.conf.d /etc/modules-load.d
  printf '# PearlOS: short press of the power button shuts the rig down cleanly.\n[Login]\nHandlePowerKey=poweroff\nHandlePowerKeyLongPress=poweroff\nPowerKeyIgnoreInhibited=yes\n' > /etc/systemd/logind.conf.d/pearl-power.conf
  timeout 10 systemctl --no-block try-reload-or-restart systemd-logind >/dev/null 2>&1 || true
fi
echo button > /etc/modules-load.d/pearl-acpi-button.conf
mkdir -p /etc/systemd/system.conf.d
printf '[Manager]\nDefaultTimeoutStopSec=10s\n' > /etc/systemd/system.conf.d/pearl-fast-stop.conf
timeout 10 modprobe button >/dev/null 2>&1 || true
if [ ! -f /etc/systemd/system/pearl-miner.service.d/pearl-stop.conf ]; then
  mkdir -p /etc/systemd/system/pearl-miner.service.d
  printf '[Service]\nTimeoutStopSec=10\nKillSignal=SIGTERM\nExecStopPost=-/usr/local/sbin/pearl-gpu-reset.sh\n' > /etc/systemd/system/pearl-miner.service.d/pearl-stop.conf
  timeout 20 systemctl daemon-reload >/dev/null 2>&1 || true
fi
if [ -x /usr/local/sbin/pearl-safety.py ]; then
  timeout 30 /usr/local/sbin/pearl-safety.py --boot || log "safety boot check failed"
fi
# dashboard reporter + network watchdog: enable, and queue a start without waiting
for svc in pearl-netwatch.service pearl-report.service pearl-bootorder.service; do
  if [ -f "/etc/systemd/system/$svc" ]; then
    timeout 20 systemctl enable "$svc" >/dev/null 2>&1 || true
    systemctl --no-block start "$svc" >/dev/null 2>&1 || true
  fi
done
# Write redacted diagnostics to PEARLOS FAT partition (non-blocking)
(/usr/local/sbin/pearl-diag.sh >/dev/null 2>&1 || true) &
if [ -f /usr/local/sbin/pearl-branding.py ]; then
  (timeout 30 python3 /usr/local/sbin/pearl-branding.py || true) &
fi
exit 0
