#!/usr/bin/env python3
"""Vaporwave / Matrix neon terminal console for PearlOS for Windows."""
import json
import os
import sys
import time
import urllib.request
import webbrowser

URL = os.environ.get("PEARL_LOCAL_URL", "http://127.0.0.1:8080")

# Enable VT100 ANSI escapes on Windows 10/11 cmd/PowerShell
if os.name == "nt":
    os.system("")


def api_get(path):
    with urllib.request.urlopen(URL + path, timeout=3) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def api_post(path, body):
    req = urllib.request.Request(
        URL + path, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def read_key_nonblocking():
    if os.name == "nt":
        import msvcrt
        if msvcrt.kbhit():
            ch = msvcrt.getwch()
            return ch.lower()
    return None


def draw(s):
    mode = (s.get("display_mode") or "neon").lower()
    c_pri = "\033[92m" if mode == "matrix" else "\033[95m"
    c_acc = "\033[32m" if mode == "matrix" else "\033[96m"
    c_ok = "\033[92m"
    c_warn = "\033[93m"
    c_bad = "\033[91m"
    c_rst = "\033[0m"

    hr = float(s.get("total_hashrate") or 0) / 1e9
    if s.get("mining_paused"):
        status = f"{c_warn}[PAUSED: {s.get('pause_reason') or 'AI active'}]{c_rst}"
    elif s.get("pool_connected"):
        status = f"{c_ok}[POOL CONNECTED]{c_rst}"
    else:
        status = f"{c_bad}[POOL DISCONNECTED]{c_rst}"

    lines = [
        "\033[2J\033[H",
        f"{c_pri}======================================================================{c_rst}",
        f"{c_pri}  VAPORWAVEOS FOR WINDOWS  //  {s.get('rig_name', '3DBRICK')}  //  {s.get('pearlos_version', '')}{c_rst}",
        f"{c_pri}======================================================================{c_rst}",
        f"  STATUS   : {status}   MODE: {c_acc}{mode.upper()}{c_rst}",
        f"  HASHRATE : {c_acc}{hr:.2f} GH/s{c_rst}   SHARES: {s.get('accepted',0)} A / {s.get('rejected',0)} R",
        f"  POOL     : {s.get('pool', '-')}",
        f"  WALLET   : {s.get('wallet', '-')}",
        f"  NET      : {s.get('lan_ip') or 'offline'}   UPTIME: {int(s.get('uptime_seconds') or 0)}s",
        f"{c_pri}----------------------------------------------------------------------{c_rst}",
        f"  {c_acc}#   GPU                         TEMP   FAN   POWER        CORE   LOAD{c_rst}",
    ]
    for g in s.get("gpus") or []:
        lines.append(
            f"  {str(g.get('index','?')):<3} {str(g.get('name',''))[:26]:<27} "
            f"{str(g.get('temp','-')):>3}C  {str(g.get('fan','-')):>3}%  "
            f"{str(g.get('power','-')):>4}/{str(g.get('plimit','-')):<4}W  "
            f"{str(g.get('core','-')):>4}M  {str(g.get('util','-')):>3}%"
        )
    if not s.get("gpus"):
        lines.append("  (No NVIDIA GPUs detected)")
    gs = s.get("gpu_sharing") or {}
    ai_list = ", ".join(gs.get("active_ai_processes") or []) or "none"
    lines += [
        f"{c_pri}----------------------------------------------------------------------{c_rst}",
        f"  AI GPU SHARING : Auto-Pause={'ON' if gs.get('auto_pause', True) else 'OFF'} | Active AI: {ai_list}",
        f"{c_pri}======================================================================{c_rst}",
        f"  Keys: [P] Pause/Resume   [M] NEON/MATRIX   [R] Restart   [B] Web UI   [Q] Quit",
    ]
    sys.stdout.write("\n".join(lines) + "\n")
    sys.stdout.flush()


def main():
    while True:
        try:
            s = api_get("/api/stats")
            draw(s)
        except Exception as e:
            sys.stdout.write(f"\033[2J\033[HWaiting for VaporwaveOS Windows service at {URL} ({e})...\n")
            sys.stdout.flush()
            s = None
        for _ in range(20):
            k = read_key_nonblocking()
            if k == "q":
                return
            if k == "b":
                webbrowser.open(URL)
            if k == "p" and s:
                try:
                    api_post("/api/gpu-sharing", {"manual_pause": not bool(s.get("mining_paused"))})
                except Exception:
                    pass
                break
            if k == "m" and s:
                nxt = "neon" if s.get("display_mode") == "matrix" else "matrix"
                try:
                    api_post("/api/display", {"mode": nxt})
                except Exception:
                    pass
                break
            if k == "r":
                try:
                    api_post("/api/miner/restart", {})
                except Exception:
                    pass
                break
            time.sleep(0.1)


if __name__ == "__main__":
    main()
