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


## Local AI handoff (v2027.01.01-win3)

GPU sharing pauses mining when a model server (Strata, llama-server, Ollama, KoboldCpp, vLLM, ComfyUI) is running and total GPU memory minus SRBMiner's memory exceeds `AI_MODEL_VRAM_THRESHOLD_MB` (default 4096). Hermes desktop and graphics clients are ignored.

Local Hermes routines can switch the GPU without administrator rights:

```powershell
& C:\ProgramData\PearlOS\app\pearl-ai.cmd status
& C:\ProgramData\PearlOS\app\pearl-ai.cmd mine
& C:\ProgramData\PearlOS\app\pearl-ai.cmd ai
```

- `mine` sets a persistent mining flag and stops Strata without disabling the repeating `StrataGlimmerServe` task then starts mining. The existing Strata watchdog checks the handoff status and does not restart Strata while mining.
- `ai` stops mining, re-enables and starts `StrataGlimmerServe`, and waits up to 180 seconds for `http://127.0.0.1:8095/health` to report that the model is loaded. It uses the Task Scheduler COM API and falls back to Start-ScheduledTask if needed.
- The selected mode persists across restarts.

The equivalent API listens on `127.0.0.1:8080`: `GET /api/ai-handoff/status`, `POST /api/ai-handoff/mine`, and `POST /api/ai-handoff/ai`. Send `Authorization: Bearer <token>` using the token in `C:\ProgramData\PearlOS\ai-handoff.token`, which is readable by XOpla, SYSTEM, and Administrators.

## v2027.01.01-win4

SRBMiner receives one algorithm and a single comma-separated list of failover pools. When pearl-ai is run by the owner of StrataGlimmerServe, the agent stops mining and the CLI starts that task as its owner. Direct API requests fall back to launching the unchanged Strata launcher in the owner's signed-in session, then wait for the existing periodic task if necessary. If D:/hermes/gpu-switch.disabled causes the Hermes watchdog to restart Strata during explicit mining mode, PearlOS stops that restarted Strata process to keep mining.

v2027.01.01-win5 also resets the Windows GPU core and memory clock offsets applied by SRBMiner when stopping mining for AI.


## v2027.01.01-win9: Force Mining and tray

Use **Force Mining** on the 3dbrick dashboard card, its detail page, or the tray menu to keep the rig in mining mode. The setting persists across restarts. While it is enabled, `ai` requests return HTTP 409 and are logged. `/api/stats`, `/healthz`, and the authenticated `/api/ai-handoff/status` report `force_mining`. Disabling Force Mining restores automatic AI-first GPU sharing.

The tray starts at Windows logon through the HKLM Run value `PearlOSTray`, replacing the old scheduled task. It shows mining notifications and a coloured status icon. The tray menu can enable an optional always-on-top hashrate widget. Saved GPU tuning is written to both the runtime state and `pearl.conf`.

## v2027.01.02-win10: GPU safety watchdog

The SYSTEM agent polls GPU temperature and fan readings every 5 seconds. A trip occurs when the core reaches HARD_MAX_TEMP (default 85 C), memory temperature reaches HARD_MAX_MEM_TEMP (default 105 C, if readable), or a fan reads 0% at or above SAFETY_FAN_HOT_TEMP (default 65 C). The watchdog lowers the power limit to 400 W, then 350 W after 10 seconds if the fault remains, and stops mining if it is still present 10 seconds later. Safety stops are logged and shown in the dashboard and as a tray notification. They override Force Mining.

Saved mining settings resume after 5 continuous minutes at or below each temperature limit minus 10 C. If AI owns the GPU, mining stays paused. On the third trip within a rolling hour that requires a stop, mining remains stopped until an explicit start or restart after the GPU is safe. The state survives agent restarts. Three consecutive sensor read failures are also treated as a fault.

Edit these limits only in C:/ProgramData/PearlOS/pearl.conf. The agent adds missing defaults without changing existing values and rejects API requests that try to change hard limits.

Windows monitors fans but does not take control of them, avoiding conflicts with ASUS Armoury Crate, ASUS Fan Control, MSI Afterburner, and the GPU's automatic fan curve. A hot GPU fan below HARD_MIN_FAN (default 30%) but above 0% produces a warning.

## v2027.01.02-win11 / win12: Windows smart fan control

The FAN CONTROL panel on the rig detail page controls Windows GPU fans through NVIDIA NVAPI. AUTO follows the fan curve, MANUAL uses a fixed percentage, and DEFAULT returns control to the NVIDIA driver. The default mining curve is 40 C: 50%, 55 C: 65%, 65 C: 80%, 70 C: 90%, and 75 C: 100%, with a 60% minimum while mining. Fans run at 100% at the critical temperature, during safety throttling, or when temperature cannot be read.

PearlOS returns the fans to NVIDIA driver control when switching to AI, when mining stops, and when the agent stops. A separate guardian process restores driver control if the agent crashes. If ASUS Armoury Crate, MSI Afterburner, or another program changes the fan setting, PearlOS records and reports the conflict and reapplies its setting while mining. While PearlOS controls the fans, it checks for such changes every 0.5 seconds. Use DEFAULT to leave fan control to other software. The temperature safety limits still come only from pearl.conf.
