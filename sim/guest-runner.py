#!/usr/bin/env python3
"""Headless test runner inside the PearlOS QEMU guest."""
import json, os, socket, subprocess, sys, time, urllib.request


def sh(cmd, timeout=20):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except Exception as e:
        return 1, "", str(e)


def cmdline_param(key, default=""):
    for tok in open("/proc/cmdline").read().split():
        if tok.startswith(key + "="):
            return tok.split("=", 1)[1]
    return default


def read_json(path, default):
    try:
        return json.load(open(path))
    except Exception:
        return default


def get_api_21550():
    try:
        with urllib.request.urlopen("http://127.0.0.1:21550", timeout=3) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


def test_f3_picker(new_password):
    """Run pearl-wifi-ui.py connect() headlessly against Courtoreillewifi with a fake curses window."""
    sys.path.insert(0, "/usr/local/sbin")
    import importlib
    mod = importlib.import_module("pearl-wifi-ui")
    events = {"prompted_for_password": False, "messages": []}

    class FakeWin:
        def getmaxyx(self): return (24, 80)
        def erase(self): pass
        def addnstr(self, *a, **kw): pass
        def refresh(self): pass
        def timeout(self, t): pass
        def getch(self): return 10

    orig_msg = mod.message
    def fake_msg(win, text, wait=True):
        events["messages"].append(text)

    def fake_ask_pw(win, ssid):
        events["prompted_for_password"] = True
        return new_password

    mod.message = fake_msg
    mod.ask_password = fake_ask_pw
    net = {"ssid": "Courtoreillewifi", "signal": 85, "security": "WPA2", "inuse": False}
    try:
        mod.connect(FakeWin(), net)
    except Exception as e:
        events["exception"] = str(e)
    return events


def main():
    scenario = cmdline_param("pearl_scenario", "single-adapter-good")
    mode = cmdline_param("pearl_mode", "baseline")
    print(f"[sim-runner] scenario={scenario} mode={mode}", flush=True)

    # Wait for pearl-boot to finish
    for _ in range(30):
        rc, st, _ = sh("systemctl is-active pearl-boot.service")
        if st in ("active", "failed"):
            break
        time.sleep(1)

    # Scenario 2: ensure BOTH adapters are connected AND Ralcomm has lower (preferred) route metric initially
    if scenario == "dual-adapter-blocked-route":
        print("[sim-runner] Scenario 2: connecting wlan2->Courtoreillewifi (metric 600) and wlan3->Ralcomm Wireless (metric 50)", flush=True)
        sh("nmcli connection modify pearl-wifi-1 ipv4.route-metric 600")
        sh("nmcli connection modify pearl-wifi-2 ipv4.route-metric 50")
        sh("nmcli device wifi rescan")
        time.sleep(3)
        sh("nmcli connection up pearl-wifi-1 ifname wlan2", timeout=30)
        sh("nmcli connection up pearl-wifi-2 ifname wlan3", timeout=30)
        print("[sim-runner] Initial dual-adapter routes:", sh("ip route show default")[1], flush=True)

    # Let NetworkManager, pearl-netwatch, pearl-miner, pearl-report run and converge
    wait_s = 35 if scenario == "dual-adapter-blocked-route" else 20
    print(f"[sim-runner] waiting {wait_s}s for services to converge...", flush=True)
    time.sleep(wait_s)

    f3_result = None
    if scenario == "wrong-pw-blocked-fallback":
        # First capture pre-F3 state (should be on Ralcomm, no internet)
        pre_routes = sh("ip route show default")[1]
        pre_nm = sh("nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device status")[1]
        print("[sim-runner] pre-F3 state:", pre_nm, "| route:", pre_routes, flush=True)
        # Now simulate user pressing F3 and selecting Courtoreillewifi with the real hotspot password
        print("[sim-runner] running F3 picker test on Courtoreillewifi...", flush=True)
        f3_result = test_f3_picker("GoodHotspot123")
        print("[sim-runner] F3 result:", json.dumps(f3_result), flush=True)
        # Give netwatch + miner + reporter 25s after F3 connect to switch route & reach pool/dashboard
        time.sleep(25)

    # Collect final observations
    _, nm_devs, _ = sh("nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device status")
    _, default_routes, _ = sh("ip route show default")
    _, resolv_ls, _ = sh("ls -la /etc/resolv.conf")
    _, resolv_cat, _ = sh("cat /etc/resolv.conf")
    _, miner_active, _ = sh("systemctl is-active pearl-miner.service")
    _, report_active, _ = sh("systemctl is-active pearl-report.service")
    _, netwatch_active, _ = sh("systemctl is-active pearl-netwatch.service")
    _, net_events, _ = sh("tail -n 20 /var/log/pearl/net-events.log 2>/dev/null || true")

    # Test DNS resolution from guest
    try:
        dns_ip = socket.gethostbyname("pearl-ca1.luckypool.io")
    except Exception as e:
        dns_ip = f"ERROR: {e}"

    pool_log = read_json("/run/sim-pool.json", {})
    dash_log = read_json("/run/sim-dashboard.json", {})
    miner_api = get_api_21550()

    pool_reached = len(pool_log.get("authorized_workers") or []) > 0
    dash_checked_in = len(dash_log.get("ingests") or []) > 0
    miner_connected = False
    if miner_api:
        algs = miner_api.get("algorithms") or []
        if algs and (algs[0].get("pool") or {}).get("connected"):
            miner_connected = True

    joined_good = "10.186.215.1" in (default_routes.splitlines()[0] if default_routes else "")
    passed = joined_good and pool_reached and dash_checked_in and miner_connected
    if scenario == "wrong-pw-blocked-fallback":
        passed = passed and bool(f3_result and f3_result.get("prompted_for_password"))

    diag_ok = False
    diag_redacted = True
    for dp in ("/boot/pearlcfg/pearl-diag.txt", "/boot/efi/pearl-diag.txt"):
        if os.path.exists(dp):
            txt = open(dp, errors="replace").read()
            if "PearlOS Diagnostics" in txt and "ip route" in txt:
                diag_ok = True
            if "GoodHotspot123" in txt or "sim-test-token-12345" in txt:
                diag_redacted = False
            break

    report = {
        "diag_file_ok": diag_ok,
        "diag_redacted": diag_redacted,
        "scenario": scenario,
        "mode": mode,
        "passed": passed,
        "joined_good_default_route": joined_good,
        "default_routes": default_routes.splitlines(),
        "nm_devices": nm_devs.splitlines(),
        "resolv_ls": resolv_ls,
        "resolv_conf": resolv_cat.splitlines(),
        "dns_pearl_ca1": dns_ip,
        "services": {"miner": miner_active, "report": report_active, "netwatch": netwatch_active},
        "pool_reached": pool_reached,
        "pool_workers": pool_log.get("authorized_workers") or [],
        "miner_api_connected": miner_connected,
        "dashboard_checked_in": dash_checked_in,
        "dashboard_ingest_count": len(dash_log.get("ingests") or []),
        "f3_result": f3_result,
        "net_events_tail": net_events.splitlines()[-10:],
    }

    os.makedirs("/mnt/sim/results", exist_ok=True)
    out_path = f"/mnt/sim/results/{scenario}-{mode}.json"
    with open(out_path, "w") as f:
        json.dump(report, f, indent=2)

    print("=== PEARL SIM REPORT ===", flush=True)
    print(json.dumps(report, indent=2), flush=True)
    print(f"=== RESULT: {'PASS' if passed else 'FAIL'} ({scenario} / {mode}) ===", flush=True)
    sys.stdout.flush()
    time.sleep(1)
    sh("sync && poweroff -f")


if __name__ == "__main__":
    main()
