#!/bin/bash
# Reset NVIDIA clock locks / offsets and return fans to driver control. Used when the miner stops
# (including shutdown), so power-off finishes quickly and GPUs are left at stock.
command -v nvidia-smi >/dev/null 2>&1 || exit 0
N=$(nvidia-smi -L 2>/dev/null | grep -c '^GPU ')
for ((i=0; i<N; i++)); do
  timeout 3 nvidia-smi -i $i -rgc >/dev/null 2>&1
  timeout 3 nvidia-smi -i $i -rmc >/dev/null 2>&1
done
timeout 5 nvidia-settings -a '[gpu:0]/GPUFanControlState=0' >/dev/null 2>&1 || true
exit 0
