#!/bin/bash
# Full flow, through detailed routing and signoff, at the signed-off point
# (tree D, grouped macros, density 60, halo 2.0/0.48), one machine count at a
# time. Congestion is ALLOWED at global routing, as in the signed-off run:
# GRT overflow is not the verdict, route__drc_errors after detailed routing is
# (gen_config.py, ALLOW). SIGNOFF=2: IR drop, Magic and KLayout DRC, and LVS.
#
#   TILES=8x4 NSMS="8 5" bash full.sh
#   TILES=8x4 NSMS=8 FROM=Magic.DRC bash full.sh    # resume an interrupted run
#   TILES=8x4 NSMS=8 HOLD_MARGIN=0.2 TAG=_hold02 bash full.sh   # variant, own run dir
#
# Appends to full_<TILES>.log (key metrics per point) and full_<TILES>.done; each
# run is runs/full_<TILES>_<NSM>. Sequential on purpose: two concurrent
# OpenROAD runs do not fit in 7.6 GB (see OPENROAD_THREADS in gen_config.py).
D=/home/tejas/projects/protocol-emulator-asic-competition/floorplan
DS=/nix/store/lrlpbc4nd373kds32zl72fd8qy2ayah0-devshell-dir   # see run.sh
export NP_LOCATION=/home/tejas/eda
export NP_RUNTIME=bwrap
TILES=${TILES:-8x4}
NSMS=${NSMS:-"8 5"}
# FROM resumes the existing run directory at that step instead of starting over.
FROM=${FROM:-}
if [ -n "$FROM" ]; then LLARGS="--from $FROM"; else LLARGS="--overwrite"; fi
SUM="$D/full_${TILES}.log"
rm -f "$D/full_${TILES}.done"
for n in $NSMS; do
  tag="full_${TILES}_${n}${TAG:-}"
  echo "=== TILES=$TILES NSM=$n ${TAG:+tag=$TAG }${HOLD_MARGIN:+hold_margin=$HOLD_MARGIN }${FROM:+(resumed from $FROM) } start $(date "+%F %H:%M") ===" >> "$SUM"
  if ! ( cd "$D" && TILES=$TILES python3 gen_config.py "$n" 60 2.0 0.48 grouped 1 2 D ) >> "$SUM" 2>&1; then
    echo "  ABORT: gen_config.py failed" >> "$SUM"
    break
  fi
  /home/tejas/eda/nix-portable nix --extra-experimental-features 'nix-command flakes' \
    shell "$DS" --command bash -c \
    "cd $D && python3 -m librelane --manual-pdk --pdk-root /home/tejas/pdk --pdk ihp-sg13cmos5l --scl sg13cmos5l_stdcell --run-tag $tag $LLARGS config.json" \
    > "$D/$tag.log" 2>&1
  rc=$?
  echo "  exit=$rc  end $(date +%H:%M)" >> "$SUM"
  M="$D/runs/$tag/final/metrics.json"
  if [ -f "$M" ]; then
    python3 - "$M" >> "$SUM" <<'PY'
import json, sys
m = json.load(open(sys.argv[1]))
keys = ["route__drc_errors", "magic__drc_error__count", "klayout__drc_error__count",
        "design__lvs_error__count", "antenna__violating__nets",
        "timing__setup__ws__corner:nom_slow_1p08V_125C", "timing__setup__ws",
        "timing__hold__ws", "design__instance__utilization",
        "design__max_slew_violation__count", "design__max_cap_violation__count",
        "design__max_fanout_violation__count", "design__power_grid_violation__count"]
for k in keys:
    print(f"  {k} = {m.get(k)}")
PY
  else
    echo "  no final/metrics.json -- flow stopped early; last lines:" >> "$SUM"
    tail -15 "$D/$tag.log" >> "$SUM"
  fi
  grep -h "Worstcase IR drop" "$D/runs/$tag"/*irdrop*/*.log 2>/dev/null | sed 's/^/  /' >> "$SUM"
done
touch "$D/full_${TILES}.done"
