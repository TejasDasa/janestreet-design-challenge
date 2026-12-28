"""Keep the Tiny Tapeout `src/` directory an exact copy of the rtl2 sources.

Tiny Tapeout's flow reads only `src/` and the files `info.yaml` lists. The
design, every testbench, the formal proofs and the FPGA build all live in
`rtl2/`. Two copies of RTL drift unless something stops them, so `src/` is
generated, never edited, and `--check` fails if any copy differs from its
source or if `info.yaml` lists a different set of files.

    python3 scripts/sync_src.py           # copy rtl2 -> src
    python3 scripts/sync_src.py --check   # gate: src matches rtl2 and info.yaml
"""
import filecmp
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RTL = os.path.join(ROOT, "rtl2")
SRC = os.path.join(ROOT, "src")

# tt_um_stt with the behavioural (flip-flop) instruction memory, in the order
# rtl2/synth_tt.ys reads them. stt_isa.vh is `include'd, not compiled.
FILES = [
    "stt_config.v", "stt_imem.v", "stt_core.v", "stt_top.v", "stt_array.v",
    "stt_fifo.v", "stt_hostbuf.v", "stt_hostport.v", "stt_iomux.v",
    "stt_chip.v", "tt_um_stt.v",
]
HEADERS = ["stt_isa.vh"]


def info_yaml_sources():
    txt = open(os.path.join(ROOT, "info.yaml")).read()
    block = re.search(r"source_files:\s*\n((?:\s+-\s*\S+\s*\n)+)", txt)
    if not block:
        return []
    return re.findall(r'-\s*"?([^"\s]+)"?', block.group(1))


def main():
    check = "--check" in sys.argv[1:]
    bad = []
    for f in FILES + HEADERS:
        src, dst = os.path.join(RTL, f), os.path.join(SRC, f)
        if check:
            if not os.path.exists(dst):
                bad.append(f"src/{f} is missing")
            elif not filecmp.cmp(src, dst, shallow=False):
                bad.append(f"src/{f} differs from rtl2/{f}")
        else:
            os.makedirs(SRC, exist_ok=True)
            shutil.copyfile(src, dst)
    listed = info_yaml_sources()
    if listed != FILES:
        bad.append(f"info.yaml source_files {listed} != {FILES}")
    extra = sorted(set(f for f in os.listdir(SRC) if f.endswith((".v", ".vh", ".sv")))
                   - set(FILES + HEADERS))
    if extra:
        bad.append(f"src/ has RTL that is not generated from rtl2: {extra}")
    if bad:
        for b in bad:
            print(f"  FAIL: {b}")
        print("FAIL: src/ is not rtl2. Run: python3 scripts/sync_src.py")
        return 1
    print(f"OK: src/ is rtl2 ({len(FILES)} sources + {len(HEADERS)} header), "
          f"and info.yaml lists exactly those sources"
          if check else f"copied {len(FILES) + len(HEADERS)} files rtl2 -> src")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
