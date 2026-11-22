#!/bin/bash
# Routability probe: how many state machines route on a given die?
#
# For each machine count, generate the tree-D config at the signed-off point
# (grouped macros, density 60, halo 2.0/0.48) and run LibreLane only as far as
# global routing, with congestion DISALLOWED. Global routing is ~2 minutes in;
# the signed-off five-machine run is ~33 minutes end to end. At 6x4 this is the
# step where six machines failed with 2,846 GCells of overflow, so it is the
# cheap question to ask before paying for a full signoff run.
#
# A pass here says global routing found no overflow. It does not say detailed
# routing, timing or signoff close -- that is a full run (gen_config.py ... 1 2 D,
# then run.sh).
#
#   TILES=8x4 NSMS="5 6 7 8" bash probe.sh
#
# Writes probe_<TILES>.log (one line per point) and probe_<TILES>.done when
# finished; each point's LibreLane output is probe_<TILES>_<NSM>.log and its run
# directory is runs/probe_<TILES>_<NSM>.
D=/home/tejas/projects/protocol-emulator-asic-competition/floorplan
DS=/nix/store/lrlpbc4nd373kds32zl72fd8qy2ayah0-devshell-dir   # see run.sh
export NP_LOCATION=/home/tejas/eda
export NP_RUNTIME=bwrap
TILES=${TILES:-8x4}
NSMS=${NSMS:-"5 6 7 8"}
SUM="$D/probe_${TILES}.log"
rm -f "$D/probe_${TILES}.done"
: > "$SUM"
for n in $NSMS; do
  tag="probe_${TILES}_${n}"
  echo "=== TILES=$TILES NSM=$n ===" >> "$SUM"
  # A point whose config did not regenerate is not a data point (sweep.sh).
  if ! ( cd "$D" && TILES=$TILES python3 gen_config.py "$n" 60 2.0 0.48 grouped 0 0 D ) >> "$SUM" 2>&1; then
    echo "  ABORT: gen_config.py failed" >> "$SUM"
    break
  fi
  /home/tejas/eda/nix-portable nix --extra-experimental-features 'nix-command flakes' \
    shell "$DS" --command bash -c \
    "cd $D && python3 -m librelane --manual-pdk --pdk-root /home/tejas/pdk --pdk ihp-sg13cmos5l --scl sg13cmos5l_stdcell --run-tag $tag --overwrite --to OpenROAD.GlobalRouting config.json" \
    > "$D/$tag.log" 2>&1
  rc=$?
  R="$D/runs/$tag"
  cong=$(grep -h -A 8 "Final congestion report" "$R"/*globalrouting*/*.log 2>/dev/null \
         | grep "^Total" | tr -s ' ')
  util=$(grep -h -m1 -i "utilization" "$R"/*globalplacement*/*.log 2>/dev/null | tr -s ' ')
  echo "  exit=$rc  congestion: ${cong:-none reported}" >> "$SUM"
  echo "  placement: ${util:-n/a}" >> "$SUM"
  grep -h -A 12 "Final congestion report" "$R"/*globalrouting*/*.log 2>/dev/null >> "$SUM"
done
touch "$D/probe_${TILES}.done"
