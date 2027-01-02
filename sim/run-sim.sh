#!/bin/bash
# PearlOS Headless QEMU Wi-Fi & Miner Test Harness
# Usage: /workspace/pearl-os/sim/run-sim.sh <scenario|all> [--mode baseline|fixed]
# Scenarios:
#   1 | wrong-pw-blocked-fallback
#   2 | dual-adapter-blocked-route
#   3 | single-adapter-good
#   all
set -euo pipefail
SIM_DIR="$(cd "$(dirname "$0")" && pwd)"
PEARL_DIR="$(dirname "$SIM_DIR")"
BASE_IMG="$PEARL_DIR/pearlos-20261231-wifi.img"
KERNEL="$SIM_DIR/kernel/vmlinuz"
INITRD="$SIM_DIR/kernel/initrd-sim.img"
MODE="fixed"
SCENARIO="${1:-all}"
shift || true
while [ $# -gt 0 ]; do
  case "$1" in
    --mode) MODE="${2:-fixed}"; shift 2 ;;
    *) shift ;;
  esac
done

case "$SCENARIO" in
  1) SCENARIO="wrong-pw-blocked-fallback" ;;
  2) SCENARIO="dual-adapter-blocked-route" ;;
  3) SCENARIO="single-adapter-good" ;;
esac

# Sync current working-tree overlay to sim/fixed-overlay (never includes private/)
rm -rf "$SIM_DIR/fixed-overlay"
mkdir -p "$SIM_DIR/fixed-overlay"
cp -a "$PEARL_DIR/overlay/." "$SIM_DIR/fixed-overlay/"
find "$SIM_DIR/fixed-overlay" -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

run_one() {
  local sc="$1"
  local snap="/tmp/pearlos-sim-${sc}-${MODE}-$$.qcow2"
  local log="$SIM_DIR/results/${sc}-${MODE}.serial.log"
  mkdir -p "$SIM_DIR/results"
  rm -f "$SIM_DIR/results/${sc}-${MODE}.json" "$snap"
  qemu-img create -q -f qcow2 -b "$BASE_IMG" -F raw "$snap"

  echo ">>> Running scenario=${sc} mode=${MODE} ..."
  timeout 360 qemu-system-x86_64     -machine pc -m 1024 -smp 4 -nographic -no-reboot     -kernel "$KERNEL" -initrd "$INITRD"     -append "root=/dev/vda3 rw console=ttyS0 nokaslr quiet pearl_sim=1 pearl_scenario=${sc} pearl_mode=${MODE}"     -drive "file=${snap},format=qcow2,if=virtio,cache=unsafe"     -virtfs "local,path=${SIM_DIR},mount_tag=simshare,security_model=none"     -nic none     >"$log" 2>&1 || true

  rm -f "$snap"
  local res="$SIM_DIR/results/${sc}-${MODE}.json"
  if [ -f "$res" ]; then
    python3 - "$res" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
status = "PASS" if r.get("passed") else "FAIL"
print(f"[{status}] {r['scenario']} (mode={r['mode']})")
print(f"  default route : {r['default_routes'][:2]}")
print(f"  nm devices    : {[d for d in r['nm_devices'] if ':wifi:' in d]}")
print(f"  resolv.conf   : {r['resolv_conf']} | DNS pearl-ca1 -> {r['dns_pearl_ca1']}")
print(f"  pool reached  : {r['pool_reached']} (workers={r['pool_workers']}) | miner API connected={r['miner_api_connected']}")
print(f"  dashboard     : checked_in={r['dashboard_checked_in']} (ingests={r['dashboard_ingest_count']})")
if r.get("f3_result") is not None:
    print(f"  F3 picker     : prompted={r['f3_result'].get('prompted_for_password')} msgs={r['f3_result'].get('messages')}")
PY
  else
    echo "[ERROR] No result JSON produced for ${sc} (${MODE}). Last 30 lines of serial log:"
    tail -n 30 "$log"
    return 1
  fi
}

if [ "$SCENARIO" = "all" ]; then
  for s in wrong-pw-blocked-fallback dual-adapter-blocked-route single-adapter-good; do
    run_one "$s"
  done
else
  run_one "$SCENARIO"
fi
