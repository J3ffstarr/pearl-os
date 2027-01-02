# PearlOS Over-the-Air Update Auto-Rollback Design

## Goal
Ensure a bad signed OTA update pushed via `pearl-update` can never strand a remote rig without internet/dashboard access or mining.

## Flow
1. **Pre-apply snapshot** (inside `pearl-update` before extracting the verified Ed25519-signed overlay):
   - Record current version from `/etc/pearl/version`.
   - Create `/var/lib/pearlos/rollback/prev.tar.gz` containing:
     - `/usr/local/sbin/pearl-*`
     - `/etc/systemd/system/pearl-*.service`, `pearl-*.timer`, `pearl-*.service.d/`
     - `/etc/NetworkManager/dispatcher.d/90-pearl-last-wifi`
     - `/etc/NetworkManager/conf.d/pearl-*.conf`
     - `/etc/pearl/version`
   - Write `/var/lib/pearlos/update-pending.json`:
     ```json
     {
       "from_version": "v2027.01.01-fix",
       "to_version": "v2027.01.02-netfix",
       "applied_at": 1798845000,
       "deadline_s": 300,
       "boots_remaining": 1
     }
     ```
2. **Verification service (`pearl-update-verify.service`)**:
   - Started non-blocking right after `pearl-update` finishes, AND enabled on boot (ConditionPathExists=`/var/lib/pearlos/update-pending.json`).
   - Polls every 15s up to `deadline_s` (default 300s / 5 min) for BOTH:
     1. **Dashboard reachability**: `pearl-report` has recorded a successful `/api/ingest` timestamp in `/var/lib/pearlos/report-state.json` newer than `applied_at` (or direct HTTP 200 to `DASHBOARD_URL` / `DASHBOARD_HOME`).
     2. **Mining health**: `pearl-miner.service` is `active` AND local API `http://127.0.0.1:21550` responds (with pool connected, or at minimum API healthy when no GPU is present in test mode).
   - **On PASS**: delete `/var/lib/pearlos/update-pending.json`, log `update-verified` event to `/var/log/pearl/net-events.log`.
   - **On FAIL (deadline exceeded without both checks passing)**:
     1. Extract `/var/lib/pearlos/rollback/prev.tar.gz` back over `/` (`tar xzf ... -C / --no-same-owner`).
     2. Run `systemctl daemon-reload`.
     3. Restart `pearl-netwatch`, `pearl-report`, `pearl-miner` (non-blocking).
     4. Remove `/var/lib/pearlos/update-pending.json` and write `/var/lib/pearlos/last-rollback.json` (surfaced to the dashboard under ALERTS on the next check-in).
     5. Never touch `pearl.conf`, Wi-Fi credentials, SSH keys, or wallet settings during rollback.
