"""Edit a protocol, check it, simulate it, run it on the RTL, emit its load image.

    python3 scripts/stt_build.py examples/ws2812.py               # check + model
    python3 scripts/stt_build.py examples/ws2812.py --rtl         # + the RTL
    python3 scripts/stt_build.py examples/ws2812.py --emit build/ws2812

A protocol is a Python file in examples/ with a `build(clock_hz)` that returns

    machines    [{"core": SttCore, "link_in": 0|1}, ...]  machine 0 first
    drive       [(machine, slot, pin)]       pin 0-7 uo_out, 8-15 uio
    read        [(machine, input, pin)]      pin 0-7 ui_in,  8-15 uio
    host_bytes  {machine: [bytes]}           pushed into its TX FIFO (optional)
    host_read   {machine: n}                 bytes to pop from its RX FIFO (optional)
    stimulus    f(t) -> {pin: level}         input pins per clock (optional)
    watch       {label: pin}                 output pins to record
    cycles      how long to run (optional)

and a `check(trace, clock_hz)` returning (ok, message), where trace maps
each watch label to one level per clock, plus "host_rx" {machine: [bytes]}.
The same check judges the Python model and the RTL, so the two are held to
the same standard and neither is the other's reference.

What each step uses, so nothing here is a second implementation:
  rows -> 32-bit words     rtl2/tb/lockstep.encode_rows (the frozen encoder)
  configuration word       rtl2/tb/lockstep.config_word
  pin-assignment chain     isa_bench/pinmap.PinPlan, which refuses plans that
                           cannot work (SPEC 11.1, 11.2)
  model                    isa_bench/stt.SttCore, the authoritative model
  loading the RTL          host/stt_host.py -- the host code a board would run
"""
import argparse
import importlib.util
import json
import os
import subprocess
import sys
from collections import deque

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for p in ("isa_bench", os.path.join("rtl2", "tb"), "host"):
    sys.path.insert(0, os.path.join(ROOT, p))

from lockstep import CFG_BITS, config_word, encode_rows   # noqa: E402
from link import Link                                     # noqa: E402
from pinmap import PinPlan                                # noqa: E402
from world import World                                   # noqa: E402

NSM = 5
STT_ROWS = 32
# Default host port: strobe and data on ui_in[7], ui_in[6] (input-only pins,
# SPEC 11.2's recommended placement), data out on the highest free uo_out pin.
HOST_STB, HOST_DIN = 7, 6


def load_example(path):
    spec = importlib.util.spec_from_file_location("stt_example", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def uses_host(design):
    if design.get("host_bytes") or design.get("host_read"):
        return True
    link_in = [m.get("link_in", 0) for m in design["machines"]]
    n = len(link_in)
    for k, m in enumerate(design["machines"]):
        acts = {a for r in m["core"].p.rows for a in r.act}
        tests = {r.test for r in m["core"].p.rows}
        if (("load" in acts or "fifo" in tests) and not link_in[k]) or \
           ("push" in acts and not (n > 1 and link_in[(k + 1) % n])):
            return True
    return False


def make_image(design, clock_hz):
    """Encode every machine and the pin plan. Returns the image dict and the
    machines' cores with their programs replaced by the decoded encoding, so
    the model runs exactly what the RTL will."""
    machines = design["machines"]
    if len(machines) > NSM:
        raise SystemExit(f"{len(machines)} machines; the chip has {NSM}")
    link_in = [m.get("link_in", 0) for m in machines] + [0] * (NSM - len(machines))
    words = []
    for m in machines:
        core = m["core"]
        w, decoded = encode_rows(core.p)
        if len(w) > STT_ROWS:
            raise SystemExit(f"{len(w)} rows; a program is at most {STT_ROWS}")
        core.p = decoded
        words.append(w)

    plan = PinPlan(nsm=NSM)
    for mk, slot, pin in design.get("drive", []):
        plan.drive(mk, slot, pin, od=machines[mk]["core"].slots[slot][1] == "od")
    for mk, i, pin in design.get("read", []):
        plan.read(mk, i, pin)
    host = None
    if uses_host(design):
        h = design.get("host_port")
        if h is None:
            free = [p for p in range(7, -1, -1) if p not in plan.out]
            if not free:
                raise SystemExit("no free uo_out pin for the host port's data out")
            h = dict(stb=HOST_STB, din=HOST_DIN, dout=free[0])
        plan.host_port(h["dout"], h["stb"], h["din"])
        host = h
    progs = [m["core"].p for m in machines] + [None] * (NSM - len(machines))
    sel, nsel = plan.chain(progs, link_in)

    image = dict(
        clock_hz=clock_hz, nsm=NSM, cfg_bits=CFG_BITS, sel_bits=nsel,
        sel=hex(sel), host=host,
        host_bytes={str(k): list(v) for k, v in design.get("host_bytes", {}).items()},
        host_read={str(k): n for k, n in design.get("host_read", {}).items()},
        machines=[],
        rows=[len(w) for w in words],
    )
    for k, (m, w) in enumerate(zip(machines, words)):
        bits = 0
        for i, word in enumerate(list(w) + [0] * (STT_ROWS - len(w))):
            bits |= word << (32 * i)
        image["machines"].append(dict(
            index=k, cfg=hex(config_word(m["core"], link_in=link_in[k])),
            imem=hex(bits), words=[hex(x) for x in w]))
    return image


def simulate_model(design, cycles):
    """Every machine in the authoritative model, sharing one set of pins.

    Each machine keeps its own World (its own FIFOs) but all of them see the
    same nets, named after pins, so one machine's output can be another's
    input exactly as on the chip. Links are the isa_bench Link."""
    machines = design["machines"]
    drive = design.get("drive", [])
    read = design.get("read", [])
    # Pins 0-7 are two different physical pins: ui_in[p] (input only) and
    # uo_out[p] (output only). Only uio, 8-15, is one pad that can be both,
    # so only there does a machine's output reach an input (SPEC 11.1).
    out_net, in_net, nets = {}, {}, {}
    for mk, m in enumerate(machines):
        core = m["core"]
        core.name = f"m{mk}"
        new_slots = []
        for s, (_, mode) in enumerate(core.slots):
            name = f"m{mk}.s{s}"
            new_slots.append((name, mode))
            nets[name] = 1 if mode == "od" else None
            for dm, ds, pin in drive:
                if (dm, ds) == (mk, s):
                    out_net[pin] = name
        core.slots = new_slots
    stim_pins = set()
    for mk, i, pin in read:
        if pin >= 8 and pin in out_net:
            in_net[pin] = out_net[pin]          # through the uio pad
        else:
            in_net[pin] = f"in{pin}"
            nets[f"in{pin}"] = 1
            stim_pins.add(pin)
    for mk, m in enumerate(machines):
        ins = list(m["core"].ins) + [None] * 2
        for dm, i, pin in read:
            if dm == mk:
                ins[i] = in_net[pin]
        m["core"].ins = [x if x in nets else "pin_unused" for x in ins[:2]]
    nets["pin_unused"] = 0

    shared = World(list(nets.items()))
    worlds = []
    for mk, m in enumerate(machines):
        w = World([])
        w.nets, w.history = shared.nets, shared.history
        w.tx_fifo = deque(design.get("host_bytes", {}).get(mk, []))
        worlds.append(w)
    links = []
    for mk, m in enumerate(machines):
        if m.get("link_in"):
            links.append(Link(machines[mk - 1]["core"], worlds[mk]))

    stim = design.get("stimulus")
    device = design.get("device")
    shared.resolve()
    for t in range(cycles):
        for l in links:
            l.begin()
        drive = dict(stim(t)) if stim else {}
        if device:
            # uo_out as it stood after the previous clock, as on the RTL.
            uo = 0
            for pin in range(8):
                h = shared.history.get(out_net.get(pin), [])
                if h and h[-1]:
                    uo |= 1 << pin
            drive.update(device(t, uo))
        for pin, v in drive.items():
            if pin in stim_pins:
                shared.nets[f"in{pin}"].drive("stim", v)
        shared.t = t
        shared.resolve()
        for w, m in zip(worlds, machines):
            w.t = t
            m["core"].step(w)
        shared.resolve()
        for name, n in shared.nets.items():
            shared.history[name].append(n.value)
        for l in links:
            l.end()
    trace = {label: shared.history[out_net[pin]] if pin in out_net else []
             for label, pin in design.get("watch", {}).items()}
    trace["host_rx"] = {mk: list(w.rx_fifo) for mk, w in enumerate(worlds)}
    errors = [e for w in [shared] + worlds for e in w.errors]
    return trace, errors


def run_rtl(example, image_path, cycles, clock_hz, module="test_load"):
    """Load the image into the RTL through the pins (host/stt_host.py) and
    record the watched pins. Runs test/test_load.py under cocotb + Icarus;
    module="test_board" drives the RTL through the demo-board adapter
    (host/tt_board.py) instead."""
    out = image_path + "." + module + "_trace.json"
    env = dict(os.environ, STT_EXAMPLE=os.path.abspath(example),
               STT_IMAGE=os.path.abspath(image_path),
               STT_CYCLES=str(cycles), STT_TRACE=out, STT_CLOCK_HZ=str(clock_hz))
    r = subprocess.run([sys.executable, os.path.join(ROOT, "test", "run_local.py"),
                        "--module", module], env=env, cwd=ROOT)
    if r.returncode or not os.path.exists(out):
        raise SystemExit("RTL run failed; see the cocotb log above")
    trace = json.load(open(out))
    trace["host_rx"] = {int(k): v for k, v in trace.get("host_rx", {}).items()}
    return trace


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("example")
    ap.add_argument("--clock-hz", type=float, default=None)
    ap.add_argument("--cycles", type=int, default=None)
    ap.add_argument("--rtl", action="store_true", help="also run it on the RTL")
    ap.add_argument("--board", action="store_true",
                    help="also run it on the RTL through the demo-board adapter (host/tt_board.py)")
    ap.add_argument("--emit", metavar="DIR", help="write image.json and the host loader")
    a = ap.parse_args()

    mod = load_example(a.example)
    clock_hz = int(a.clock_hz or getattr(mod, "CLOCK_HZ", 50_000_000))
    design = mod.build(clock_hz)
    image = make_image(design, clock_hz)
    cycles = a.cycles or design.get("cycles", 5000)
    name = getattr(mod, "NAME", os.path.splitext(os.path.basename(a.example))[0])

    print(f"== {name} at {clock_hz / 1e6:g} MHz")
    for m in image["machines"]:
        print(f"  machine {m['index']}: {len(m['words'])} rows of {STT_ROWS}, "
              f"config {image['cfg_bits']} bits"
              + (", linked from the previous machine" if design["machines"][m["index"]].get("link_in") else ""))
    print(f"  pin assignment: {image['sel_bits']} bits; host port: "
          + (f"stb ui_in[{image['host']['stb']}], din ui_in[{image['host']['din']}], "
             f"dout uo_out[{image['host']['dout']}]" if image["host"] else "not used"))

    out_dir = a.emit or os.path.join(ROOT, "build", name)
    os.makedirs(out_dir, exist_ok=True)
    image_path = os.path.join(out_dir, "image.json")
    with open(image_path, "w") as f:
        json.dump(image, f, indent=1)
    if a.emit:
        import shutil
        shutil.copyfile(os.path.join(ROOT, "host", "stt_host.py"),
                        os.path.join(out_dir, "stt_host.py"))
        shutil.copyfile(os.path.join(ROOT, "host", "tt_board.py"),
                        os.path.join(out_dir, "tt_board.py"))
        print(f"  emitted {image_path}, stt_host.py and tt_board.py")

    # SCENARIOS: one image, several worlds. The example reads STT_SCENARIO in
    # build() and check(); it is in the environment, so the RTL runs see it.
    scenarios = getattr(mod, "SCENARIOS", [None])
    ok_all = True
    for sc in scenarios:
        sc_image = image_path
        if sc is not None:
            os.environ["STT_SCENARIO"] = sc
            print(f"  -- scenario {sc}")
            design = mod.build(clock_hz)
            # make_image also swaps this design's programs for their decoded
            # encoding, so the model runs what the RTL runs.
            img = make_image(design, clock_hz)
            if img["machines"] != image["machines"] or img["sel"] != image["sel"]:
                raise SystemExit("a scenario changed the programs; scenarios may only change the world")
            # The world can include host bytes, which travel in the image, so
            # each scenario's RTL run loads its own.
            sc_image = os.path.join(out_dir, f"image.{sc}.json")
            with open(sc_image, "w") as f:
                json.dump(img, f, indent=1)
        cyc = a.cycles or design.get("cycles", 5000)
        trace, errors = simulate_model(design, cyc)
        ok, msg = mod.check(trace, clock_hz)
        print(f"  model ({cyc} cycles): {'PASS' if ok and not errors else 'FAIL'}  {msg}")
        for e in errors[:5]:
            print(f"    model error: {e}")
        ok_all &= ok and not errors
        if a.rtl:
            trace = run_rtl(a.example, sc_image, cyc, clock_hz)
            ok, msg = mod.check(trace, clock_hz)
            print(f"  RTL   ({cyc} cycles after load): {'PASS' if ok else 'FAIL'}  {msg}")
            ok_all &= ok
        if a.board:
            trace = run_rtl(a.example, sc_image, cyc, clock_hz, module="test_board")
            ok, msg = mod.check(trace, clock_hz)
            print(f"  board adapter on RTL ({cyc} hand clocks): {'PASS' if ok else 'FAIL'}  {msg}")
            ok_all &= ok
    print("OK" if ok_all else "FAIL")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
