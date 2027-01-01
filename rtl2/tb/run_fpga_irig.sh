#!/usr/bin/env bash
# FPGA bring-up only. Builds a fresh irig_b ROM in a scratch directory (the
# tracked rtl2/stt_rom.vh is never touched), runs tb_fpga_irig.v on the whole
# FPGA design -- feeder, IRIG-B generator on machine 0, decoder on machine 1
# -- for about 3.3 s of IRIG-B, and checks LOCK and PPS against the
# generator's frame starts. Takes several minutes.
#
# Needs iverilog and vvp on PATH.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
SRCS="rtl2/stt_fpga_top.v rtl2/stt_loader.v rtl2/stt_hostread.v rtl2/stt_ethfeed.v rtl2/stt_responder.v
      rtl2/tt_um_stt.v rtl2/stt_chip.v rtl2/stt_array.v rtl2/stt_top.v
      rtl2/stt_core.v rtl2/stt_config.v rtl2/stt_imem.v rtl2/stt_iomux.v
      rtl2/stt_fifo.v rtl2/stt_hostbuf.v rtl2/stt_hostport.v
      rtl2/tb/fpga_sim_stubs.v"
python3 scripts/gen_fpga_rom.py --program irig_b --nsm 2 -o "$TMP/stt_rom.vh" > /dev/null
iverilog -g2012 -DSTT_NSM=2 -I "$TMP" -I rtl2 -s tb_fpga_irig \
    -P tb_fpga_irig.LOG="\"$TMP/events.txt\"" -o "$TMP/sim" rtl2/tb/tb_fpga_irig.v $SRCS
vvp -n "$TMP/sim" | grep -v '^VCD'
python3 - "$TMP/events.txt" <<'EOF'
import sys
from bisect import bisect_right
G, P, L = [], [], []
for line in open(sys.argv[1]):
    k, *v = line.split()
    {"G": G, "P": P}.get(k, L).append(tuple(map(int, v)) if k == "L" else int(v[0]))
fs = 15.625e6
# The feeder starts every frame at its Pr, so frame starts are generator
# rising edges 0, 100, 200, ...
starts = G[0::100]
lock_on = [t for t, v in L if v == 1]
lock_off = [t for t, v in L if v == 0]
lat, stray = [], []
for p in P:
    i = bisect_right(G, p) - 1
    if i >= 0 and i % 100 == 0:
        lat.append(p - G[i])
    else:
        stray.append(p)
due = [s for s in starts if lock_on and s > lock_on[0]]
ok = (len(lock_on) == 1 and not lock_off and len(due) >= 2
      and len(lat) == len(due) and len(set(lat)) == 1 and not stray)
print(("PASS" if ok else "FAIL") + f": FPGA design, {len(G)} IRIG-B bits ({len(starts)} frame starts); "
      f"LOCK at {lock_on[0] / fs:.4f} s" if lock_on else "FAIL: never locked")
print(f"  PPS on {len(lat)} of {len(due)} frame starts after lock, {sorted(set(lat))} clock(s) "
      f"after the generated edge; {len(stray)} stray pulse(s); frame period "
      f"{(starts[-1] - starts[-2]) / fs:.6f} s")
sys.exit(0 if ok else 1)
EOF
echo "OK: tb_fpga_irig"
