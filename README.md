# PearlOS - free mining OS for Pearl (PRL) with SRBMiner-MULTI

PearlOS is a minimal Ubuntu 24.04 based mining OS that replaces HiveOS. It is free.
It boots from USB, logs in automatically on the console, starts SRBMiner-MULTI 4.0.1
on the pearlhash algorithm, applies your GPU power limits and clocks, restarts the
miner if it crashes or the hashrate stays at 0, and shows a status page on your network.

## Files
- pearlos-YYYYMMDD.img.xz  compressed flashable image (unpacks to a 10 GB .img)
- build-image.sh          rebuilds the image (sudo ./build-image.sh)
- install.sh              turns a fresh Ubuntu Server 24.04 install into PearlOS (sudo ./install.sh)
- overlay/                scripts, systemd units and default config copied onto the system

## 1. Flash the USB
1. Unpack the .xz (Windows: 7-Zip; Linux/Mac: xz -dk pearlos-YYYYMMDD.img.xz).
2. Write the .img to a USB stick (8 GB or larger; your 64 GB Samsung sticks are fine) with
   Rufus (select the .img, DD mode if asked) or balenaEtcher.
   Linux: sudo dd if=pearlos-YYYYMMDD.img of=/dev/sdX bs=4M status=progress conv=fsync
   Flashing erases the stick. Do not flash the stick a rig is currently running HiveOS from
   until you are happy with PearlOS; use a spare stick first.
3. In the BIOS, turn Secure Boot OFF (the image is not signed with shim) and boot the USB.
   Both UEFI and legacy BIOS boot are supported.

## 2. Edit the config
Plug the USB into a Windows PC. The FAT partition named PEARLOS contains pearl.conf
(plus README.txt). Edit pearl.conf in Notepad and save.

Pre-filled from your HiveOS flight sheet LP_PEARL_SRBMINER:
    WALLET=prl1pmkd6yahjatw5csehms4n5a8zcc4zpvys9aavyeh7xyrcqgvr00fsh6595k
    POOL=pearl-ca1.luckypool.io:3360
    ALGO=pearlhash
Set WORKER_NAME per rig, for example WORKER_NAME=BOTTOM_RIG (also becomes the hostname).
If empty, the hostname is used.

Overclocks (PROFILE=auto):
- RTX 4090 machine (3DBRICK): power limit 400 W, locked core 2505 MHz, core offset +250
- RTX 3060 Ti / 3070 rigs: power limit 180 W, locked core 1560 MHz, core offset +150, locked mem 5001
- PROFILE=bottom uses BOTTOM_RIG's HiveOS power limits 140,160,160,160,160,160
- PROFILE=manual uses the POWER_LIMIT / LOCK_CORE_CLOCK / CORE_OFFSET / LOCK_MEM_CLOCK /
  MEM_OFFSET / FAN lists (comma separated, GPU 0,1,2... in nvidia-smi order)
- PROFILE=none applies nothing
EXTRA_ARGS is appended to the miner command, e.g. EXTRA_ARGS=--gpu-kernel 2

On an installed system (install.sh) the config is /etc/pearl/pearl.conf.
Saving a change restarts the miner automatically within about 30 seconds.

Resulting miner command (3060 Ti rig example):
    SRBMiner-MULTI --disable-cpu --algorithm-gpu pearlhash --pool pearl-ca1.luckypool.io:3360 \
      --wallet prl1... --worker BOTTOM_RIG --password x --tls false \
      --api-enable --api-port 21550 --gpu-coffset 150

## 3. SSH and status
- Find the rig IP on your router, or read it on the rig's screen.
- SSH: ssh miner@RIG_IP   default password: pearl  (change it with passwd, or put
  SSH_PASSWORD=newpassword in pearl.conf before first boot)
- Status page: http://RIG_IP:8080   (JSON at http://RIG_IP:8080/api)
- Miner log: journalctl -u pearl-miner -f   or /var/log/pearl/srbminer.log
- Watchdog log: journalctl -u pearl-watchdog ; /var/log/pearl/pearl.log
- Restart miner: sudo systemctl restart pearl-miner
- SRBMiner's own API: http://RIG_IP:21550 is only reachable locally on the rig.

## Watchdog
- systemd restarts SRBMiner if it exits.
- If total hashrate is 0 or the miner API is dead for ZERO_HASHRATE_SECONDS (default 300)
  after STARTUP_GRACE_SECONDS (default 240), the miner is restarted.
- After REBOOT_AFTER_RESTARTS (4) such restarts within REBOOT_WINDOW_MINUTES (30), the rig reboots.
- After MAX_WATCHDOG_REBOOTS (5) watchdog reboots in a row it stops trying, to avoid a reboot loop.
- If NVIDIA cards are on the PCI bus but the driver sees none, the rig reboots.

## Notes
- NVIDIA driver: nvidia-driver-595-open (595.112) with kernel 6.8. Your HiveOS rigs run 550.142 / 595.91.07.
- SRBMiner dev fee on pearlhash is 2%.
- All your GPUs are NVIDIA, so no AMD support is configured.

## Wi-Fi
All three rigs have a Wi-Fi adapter (HiveOS shows wlan0, and wlan1 on 3DBRICK). PearlOS includes
NetworkManager, wpasupplicant and linux-firmware for common Intel, Realtek, MediaTek and Atheros adapters.
Ethernet keeps working with DHCP and is preferred whenever a cable is plugged in.

Edit pearl.conf on the PEARLOS partition and fill in up to 10 networks:

    WIFI_COUNTRY=CA
    WIFI1_SSID=HomeWiFi
    WIFI1_PASSWORD=your-password
    WIFI1_PRIORITY=
    WIFI2_SSID=ShopWiFi
    WIFI2_PASSWORD=other-password
    #WIFI2_HIDDEN=yes

- Blank WIFI1_SSID disables that slot. Blank password means an open network.
- PRIORITY: higher number is preferred. Default is WIFI1 first, then WIFI2, and so on.
- The last network that connected successfully is saved and tried first on the next boot,
  then the rig falls back through the others.
- HIDDEN=yes for networks that do not broadcast their name.
- Put a value in "quotes" if it contains # or starts/ends with a space.
- Changes are applied within about 30 seconds, no reboot needed.

Check Wi-Fi: the status page http://RIG_IP:8080 shows Ethernet and Wi-Fi state, SSID, signal and IP.
On the rig: nmcli device ; nmcli connection show ; cat /var/lib/pearlos/last-wifi

If there is no network connection, the miner waits up to NET_WAIT_SECONDS (180) for one, and the
watchdog does not restart the miner or reboot the rig while the network is down.

## On-screen display (monitor attached)
The first console (tty1) shows a HiveOS-style status screen, text only, no desktop, refreshed every 5 seconds:
rig/worker name, uptime, Ethernet/Wi-Fi status and IP, total hashrate, accepted/rejected shares, and a
prominent pool line: green "POOL: CONNECTED  pool  ping ms  uptime" or red "POOL: DISCONNECTED / RECONNECTING".
Below that is one row per GPU: index, model, hashrate, core temp, memory/hotspot temp if the driver reports it,
fan %, power, core and memory clocks, load. Temperatures are green, yellow from 70 C, red from 80 C.
It runs at the lowest CPU priority with a small CPU limit.
For a login shell press Alt+F2 (tty2), user miner.
Stop/start the display: sudo systemctl stop pearl-display / sudo systemctl start pearl-display

## SSH host keys
Each rig generates its own SSH host keys on first boot, so rigs do not share keys.

## Look and themes
The tty1 display and the web page use a dark neon style (hot pink, purple, cyan, green).
Set THEME=VAPORWAVE, CYBERGREEN or AMBER in pearl.conf.
The console display uses coloured text only and refreshes about once per second at the lowest CPU priority.
The web page animations (digital rain, glow, pulsing pool badge, hashrate sparkline) run in your browser, not on the rig.

## Security
PearlOS is meant to be used only on your home network. Do not forward its ports on your router.

- **Password:** the default miner/pearl login is disabled. On first boot the rig creates a random
  password for user miner and shows it on the tty1 display (the monitor). Write it down.
  To choose your own, put SSH_PASSWORD=yourpassword in pearl.conf before or after boot; it is applied
  and then removed from pearl.conf. You can also change it with passwd after logging in.
- **SSH keys:** put your public key in SSH_AUTHORIZED_KEY=ssh-ed25519 AAAA... in pearl.conf.
  Set SSH_PASSWORD_LOGIN=no to allow key login only (ignored if no key is configured).
- **sudo:** miner must type its password for sudo, except in key-only mode.
- **fail2ban** blocks an IP for 1 hour after 5 failed SSH logins in 10 minutes.
- **Firewall (ufw):** incoming connections are denied except SSH (22) and the status page (WEB_PORT, default 8080),
  and only from private LAN addresses (192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12).
  SRBMiner's API (port 21550) has no option to listen on localhost only, so the firewall blocks it from the network.
- **Status page** is read-only (GET only) and shows only a shortened wallet. Set STATUS_PASSWORD=... in pearl.conf
  to require a password (user name can be anything).
- **Config partition:** the PEARLOS partition is mounted so only root can read or write it, because it holds
  Wi-Fi passwords. Edit it from Windows with the stick plugged into a PC, or on the rig with sudo nano.
- **Wallet change alert:** the rig stores a fingerprint of WALLET. If WALLET changes, it logs "WALLET CHANGED"
  (/var/log/pearl/pearl.log) and shows a red WALLET CHANGED banner on the tty1 display and the status page.
  To clear the banner after checking: sudo rm /var/lib/pearlos/wallet-alert
- **SSH host keys** are generated separately on each rig at first boot.

## Rig presets
The PEARLOS partition contains ready-made configs:
- pearl.conf.bottom-rig: WORKER_NAME=BOTTOM_RIG, PROFILE=bottom (power 140,160,160,160,160,160 W, core +150, lock core 1560, lock mem 5001), RIG_PROFILE=home-rig
- pearl.conf.top-rig: WORKER_NAME=Top-Rig, PROFILE=auto (Top Rig HiveOS values: power 180 W, core +150, lock core 1560, lock mem 5001), RIG_PROFILE=home-rig
- pearl.conf.3dbrick: WORKER_NAME=3DBRICK, PROFILE=auto (RTX 4090: power 400 W, core +250, lock core 2505), RIG_PROFILE=portable, two blank Wi-Fi slots (WIFI1 priority 20, WIFI2 priority 10); real SSIDs and passwords live only in the private 3DBRICK config written at install with install-to-disk.sh --conf

Copy the preset for the rig over pearl.conf, for example on the rig: sudo cp /boot/efi/pearl.conf.bottom-rig /boot/efi/pearl.conf

RIG_PROFILE=home-rig: Ethernet only, Wi-Fi turned off, firewall allows SSH and the status page only from 192.168.1.0/24 (LAN_SUBNET).
RIG_PROFILE=portable: Wi-Fi with the saved networks, firewall allows private LAN ranges (192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12).

## Control API (for a dashboard)
Runs on the status page port (8080), LAN only through the firewall.
- GET /api/stats : JSON with rig name, uptime, total and per-GPU hashrate, temps, fans, power, clocks, pool and pool status, network.
- POST /api/oc : change overclocks. Disabled unless CONTROL_TOKEN is set in pearl.conf.
  Header: Authorization: Bearer <CONTROL_TOKEN>
  Body: {"gpus":[{"index":0,"power_limit":160,"core_offset":150,"mem_offset":0,"lock_core_clock":1560,"lock_mem_clock":5001,"fan":70}], "fan_curve":[[50,40],[70,70]]}
  Only the fields given are changed. Values are saved to pearl.conf (PROFILE becomes manual) and the miner is restarted.
  fan_curve and fan are no longer written to pearl.conf: they go to /var/lib/pearlos/fan-control.json and pearl-fan applies them (miner not restarted).
- POST /api/miner/restart : restarts the miner. Same token header.
Example: curl -H "Authorization: Bearer TOKEN" http://RIG_IP:8080/api/stats

## Install from a running HiveOS rig
install-to-disk.sh downloads the release image parts, checks sha256, writes the image to a USB stick,
and sets the next boot (once) to that stick. It refuses to write to the disk the running system booted from.

    sudo bash install-to-disk.sh --list
    sudo bash install-to-disk.sh --target /dev/sdX
    sudo bash install-to-disk.sh --target /dev/sdX --conf pearl.conf.3dbrick

--conf writes that config file to the stick as pearl.conf.

## Display modes: neon and matrix (v2026.12.31-matrix)
- DISPLAY_MODE=neon|matrix in pearl.conf sets the default (neon).
- The dashboard's MATRIX / NEON button (or POST /api/display) saves the choice in /var/lib/pearlos/display-mode,
  which overrides DISPLAY_MODE. The tty1 display picks it up within a fraction of a second. The miner is not restarted
  (pearl.conf is deliberately not rewritten, because the watchdog restarts the miner when pearl.conf changes).
- matrix: full-screen green digital rain on tty1 with a stats box (rig name, total hashrate, pool CONNECTED/DISCONNECTED,
  max temp, per-GPU temps, plus the SSH password while it is still the first-boot one, and a WALLET CHANGED warning).
  About 6 fps, text only, Nice=19.

## Updating a rig over the network (no reflash)
Rigs flashed with v2026.12.31-wifi do not have pearl-update yet. Run this once over SSH on the rig:

    curl -fsSL https://github.com/J3ffstarr/pearl-os/releases/latest/download/pearl-update | sudo bash

After that: `sudo pearl-update` (latest) or `sudo pearl-update <tag>`, or token-protected POST /api/update {"tag": "..."}.
pearl-update downloads the release's overlay tarball, checks its sha256, backs up the replaced files to
/var/lib/pearlos/update-backup/, installs them, and restarts only pearl-display and pearl-status. It never writes pearl.conf.

Extra control endpoints (Authorization: Bearer <CONTROL_TOKEN>):
- POST /api/display  body {"mode":"neon"} or {"mode":"matrix"}
- POST /api/update   body {} or {"tag":"v2026.12.31-matrix"}
- GET /api/stats now also returns display_mode and pearlos_version.

## Smart fan control (v2026.12.31-fan)
pearl-fan.service (Nice=19) checks every 3 seconds, for each NVIDIA GPU, and sets the fan speed.
- FAN_MODE=auto (default): the fan curve drives the fans. Linear interpolation between points, about 3 C hysteresis so the
  speed does not hunt, ramp limiting (up immediately, down at most 5 % per cycle), floor FAN_MIN (40 %), and 100 % at or above
  FAN_CRIT_TEMP (80 C core) or FAN_CRIT_MEM_TEMP (100 C memory, when the driver reports memory temperature).
- FAN_MODE=manual: fixed speed from FAN= (a comma list sets each GPU).
- FAN_MODE=default: fans go back to the NVIDIA driver's own control.
- Default curve FAN_CURVE="40:40,55:55,65:75,72:90,78:100" (temp:fan%). Optional per-GPU FAN_CURVE_GPU0=...
- How speeds are set: NVML nvmlDeviceSetFanSpeed_v2 through libnvidia-ml.so.1 (driver 520 or newer). This needs no X server.
  If NVML cannot set a speed, nvidia-settings is tried, which only works with an NVIDIA X server (PearlOS has none, so NVML is the main path).
  Temperatures come from NVML, or from nvidia-smi if NVML cannot be loaded.
- Fail-safe: if temperatures cannot be read, no GPU is found, or the service stops or crashes, the fans are set to 100 %.
  The tty1 display (neon and matrix) shows FAN FAIL-SAFE, and GET /api/stats reports fan_failsafe.
- The display shows FAN AUTO, FAN MANUAL or FAN DEFAULT.
- Live changes from the dashboard are saved in /var/lib/pearlos/fan-control.json, which overrides pearl.conf.
  pearl.conf is not written, so the watchdog does not restart the miner. The miner no longer gets --gpu-fan; pearl-fan owns the fans.
- POST /api/fan  header Authorization: Bearer <CONTROL_TOKEN>
  body {"mode":"auto"|"manual"|"default", "curve":"40:40,55:55,..." or [[40,40],[55,55],...], "min":40, "crit":80, "mem_crit":100, "manual":[60,60]}
  Any subset is allowed.
- GET /api/stats also returns fan_mode, fan_curve, fan_min, fan_crit_temp, fan_failsafe, fan_failsafe_reason, fan_service,
  and per GPU fan_target and fan (actual).

## Overclock safety net, hard limits, and signed updates (v2026.12.31-safety)
- **Overclock probation (pearl-safety.service, Nice=19):** every new OC, power, or fan setting applied via the API
  runs on probation (default 10 minutes, PROBATION_SECONDS=600 in pearl.conf). Settings are stored in runtime files
  (/var/lib/pearlos/oc-runtime.json and /var/lib/pearlos/fan-control.json), not pearl.conf.
  If during probation the miner crashes/restarts, a GPU throws an NVIDIA Xid error in dmesg, nvidia-smi returns ERR,
  any GPU drops to 0 hashrate after startup grace, temperature hits HARD_MAX_TEMP, or the rig reboots unexpectedly,
  pearl-safety automatically reverts to the last-known-good (LKG) settings and flags the revert on the tty1 display
  (neon and matrix) and in GET /api/stats. After probation passes cleanly, settings are promoted to LKG.
  Unproven settings never apply at boot (pearl-boot.sh runs pearl-safety.py --boot before the miner or fan service starts).
- **Hard limits (pearl.conf only, never writable via API):**
  HARD_MAX_TEMP (default 85 C), HARD_MAX_MEM_TEMP (default 105 C), HARD_MAX_POWER (per-GPU W cap), HARD_MIN_FAN (default 30 %).
  API requests beyond these limits are clamped and reported in the response; pearl-oc.sh and pearl-fan.py also enforce them.
- **Signed updates (Ed25519 + SHA-256):**
  pearl-update verifies both the SHA-256 checksum and the Ed25519 signature (.sig) against the rig's pinned public key
  (/etc/pearl/update-signing.pub) and refuses unsigned or tampered releases.
  Note: rigs flashed with earlier images (v2026.12.31-wifi / -matrix / -fan) have the older sha256-only pearl-update;
  running pearl-update once to v2026.12.31-safety installs the signing-aware pearl-update and public key, after which all
  updates require a valid Ed25519 signature.
- New token-protected endpoints: POST /api/safety/ack, POST /api/safety/revert.

## Mining sheets & miner versions (v2026.12.31-sheets)
- **POST /api/sheet** (token-protected): writes a runtime mining sheet to /var/lib/pearlos/sheet.json (coin, algo,
  miner_version, pools with failover, wallet, worker_template, password, tls, extra_args, optional oc) and restarts
  only pearl-miner.service. pearl.conf is not modified so the watchdog does not fight it.
- **GET /api/miner/versions** and **POST /api/miner/version** (token-protected): download a specific SRBMiner-Multi
  version from its official GitHub release, verify SHA-256 (or record hash on first download with a warning if upstream
  publishes no checksum), keep versions side-by-side under /opt/pearl/srbminer/, switch active version, or revert.

## Screen modes and Matrix colors (v2027.01.02-linux3)
- DISPLAY_MODE=neon|matrix|retro|clock|graph|slideshow.
- MATRIX_COLOR=green|red|blue; DISPLAY_SLIDESHOW_MODES=matrix,retro,clock,graph; DISPLAY_SLIDESHOW_SECONDS=15.
- POST /api/display accepts {"mode":"matrix","matrix_color":"blue"}; either field may be sent alone.
  Dashboard changes are stored in /var/lib/pearlos and do not rewrite pearl.conf or restart the miner.
- Every mode includes a farm strip. The display polls /api/rig/farm-summary every 30 seconds using the rig's DASHBOARD_TOKEN.
- On tty1 the display uses /dev/fb0 for truecolor and an embedded katakana font, falling back to the text console.
  DISPLAY_BACKEND=auto|framebuffer|terminal; DISPLAY_FPS controls Matrix (default 4, range 1-8).
- Tests: python3 sim/test_display_screens.py and python3 sim/test_display_screens.py --benchmark.
- Saved display choices and explicit DISPLAY_MODE settings are preserved. If neither exists, the display starts in slideshow mode.
- To prepare dashboard selectors:
  python3 sim/prepare-display-dashboard.py (add --apply when ready).
