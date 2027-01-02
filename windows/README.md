# PearlOS for Windows

Windows mining client for **3DBRICK / TESTBENCH** managed by the same Pearl Rigs dashboard as PearlOS Linux.

## Features
- **Single-rig dual-OS**: Reports as the same rig (`id: 3dbrick`, worker `3DBRICK`) with `os: "pearlos-windows"` so the dashboard shows one card with whichever OS is active.
- **Shared settings sync**: OC, pool/sheet, fan, display mode, miner version, and GPU sharing settings sync automatically from the dashboard across both PearlOS Linux and Windows.
- **One-click OS Switcher**: Switch between Windows and PearlOS Linux directly from the dashboard (`bcdedit /set {fwbootmgr} bootsequence` on Windows, `efibootmgr -n` on PearlOS Linux).
- **Automatic AI GPU Sharing**: Watches `nvidia-smi` compute processes and automatically pauses SRBMiner + unlocks GPU clocks whenever Hermes / Strata / Muse Glimmer 1.5 (or another AI workload) uses the RTX 4090, then resumes once idle.
- **Signed OTA Updates**: Verifies SHA-256 + Ed25519 signatures using the same pinned public key as PearlOS Linux.
- **Vaporwave / Matrix Neon UI**: Local terminal console (`pearl_console.py`), local web UI (`http://127.0.0.1:8080`), and system tray helper (`pearl-tray.ps1`).

## Install (One-Click)
1. Download and unzip `pearlos-windows-<tag>.zip`.
2. Right-click `Install-PearlOS-Windows.ps1` -> **Run with PowerShell** (click **Yes** on the UAC prompt), or run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\Install-PearlOS-Windows.ps1 -DashboardToken "<YOUR_TOKEN>"
   ```
3. If you didn't pass `-DashboardToken`, edit `C:\ProgramData\PearlOS\pearl.conf` and replace `CHANGE_ME_DASHBOARD_TOKEN` with your rig token.

## Uninstall
Run `Uninstall-PearlOS-Windows.ps1` (pass `-PurgeConfig` to also delete `C:\ProgramData\PearlOS\pearl.conf`).
