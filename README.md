![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg) ![](../../workflows/fpga/badge.svg)

# Hydra — a programmable protocol emulator ASIC
 
An open-source protocol emulator for the [Jane Street ASIC design
competition](https://blog.janestreet.com/protocol-emulator-asic-competition/),
targeting IHP's 130nm CMOS5L process through Tiny Tapeout: **8×4 tiles, five
machines, 45 MHz**, hardened and prechecked by this repository's own CI.
 
Five independent state machines bit-bang hardware protocols from firmware.
Each executes one 32-bit row per clock cycle — no pipeline, no stalls, no
skipped cycles — which makes protocol timing something you read off the
program rather than count and hope about. Which protocols the chip speaks is
reprogrammable after fabrication.
 
In the code and the specification each machine is an **STT**
(state-transition table), which is why files and the Tiny Tapeout top module
are named `stt_*` and `tt_um_stt`.
 
Implemented and passing: UART TX, UART RX, SPI mode 0, I²C master, USB
low-speed token TX, JTAG TAP, CAN, and a UART protocol detector, all in
simulation; plus a USB low-speed receiver and an I²C target against the Python
models. On FPGA hardware: UART TX and RX and USB LS TX→RX. **SPI has not yet
worked on hardware.**
 
## Start here
 
- **[`docs/SPEC.md`](docs/SPEC.md)** — the normative specification. The single
  source of truth for the instruction set, the timing model and the chip
  boundary. If you read one thing, read this.
- **[`docs/new-protocol.md`](docs/new-protocol.md)** — try a protocol the
  chip was not designed for, without touching the RTL: edit a file in
  `examples/`, then `python3 scripts/stt_build.py examples/ws2812.py --rtl`
  runs it on the model and on the RTL, loaded through the pins.
- **[`docs/writeup.md`](docs/writeup.md)** — the story: where the design
  started, what changed and why, and what the submitted chip can do.
- **[`docs/validation.md`](docs/validation.md)** — the evidence table: every
  validated claim with the method that established it (hardware, simulation,
  formal, gate-level or signoff) and the artifact that reproduces it, plus what
  is **not** validated. Read this before citing any result.
- **[`docs/formal.md`](docs/formal.md)** — five properties of the decode and
  control logic proved over the whole input space, each with the deliberate
  break that must make it fail, and the three specification gaps the exercise
  exposed.
- **[`docs/row-format-decision.md`](docs/row-format-decision.md)** — how the
  row format was chosen, and what the alternatives cost.
- **[`docs/area-study.md`](docs/area-study.md)** — the area and integration
  measurements, including §8's record of conclusions that turned out to be
  wrong.
- **[`docs/fpga-bringup.md`](docs/fpga-bringup.md)** — the bench wiring for the
  FPGA bring-up stages, and what a passing bring-up run does not show.
- **[`docs/i2c-target.md`](docs/i2c-target.md)** — the first program that
  responds rather than initiates, and the response-latency number that
  generalises past I²C.
## The instruction set in one paragraph
 
A row says one thing: *when this test passes, do these actions, then go
there*. Ten test codes read the timer, two counters, a shift-register bit,
input pins, or FIFO status. Thirteen bits encode actions inline across five
mutually-exclusive groups. Eight bits name a branch target, and a two-bit mode
derives both the true and false exits from it. There is no implicit
fall-through — every row carries its own successor, which is what lets a
single self-looping row be a precise wait. A program is at most 32 rows.
 
## Repository layout
 
| Path | What's in it |
|---|---|
| `spec/` | `isa.json`, the machine-readable encoding source, plus the generator and conformance checker |
| `docs/` | The specification and the written arguments |
| `rtl2/` | The implementation: five machines, iomux, host interface, TT-legal top |
| `isa_bench/` | Python ISA models, the protocol programs, and the device models they run against |
| `rtl/` | **Superseded.** A structural harness written to measure area under the previous row format. It has never passed a functional test and is kept only so the area study stays reproducible. |
| `floorplan/` | Place-and-route configuration and results |
| `pdn_test/` | The CFGMEM power-integration recipe and its test harness |
 
## Building and testing
 
**Prerequisites:** Python 3.11+, Yosys, Icarus Verilog and SymbiYosys (the
[OSS CAD Suite](https://github.com/YosysHQ/oss-cad-suite-build) has all
three), and cocotb for the RTL suites: `pip install -r test/requirements.txt`.
If cocotb lives in a different Python, point `COCOTB_PY` at it.

| command | what it runs | time* |
|---|---|---|
| `make check` | spec drift, `src/` = `rtl2/`, every protocol example on the model, latch and slope gates, the area gates (it synthesizes first if `build/` is empty), every model benchmark, all formal proofs, the mutation floor | 3.5 min |
| `make rtl2-full` | the RTL against the Python model, cycle by cycle: reference programs, mutants, random programs, five machines at once, FIFOs, host port, chip boundary, links | 2 min |
| `make formal` | every SymbiYosys property, and the deliberate break for each that must fail | 1.5 min |
| `make examples-rtl` | every protocol in `examples/`, loaded into the RTL through the pins ([docs/new-protocol.md](docs/new-protocol.md)) | 10 s |
| `cd test && make` | the Tiny Tapeout template test (`test/test.py`), which CI also runs on the gate-level netlist | 5 s |

\* Measured from a fresh clone on a 16-thread machine under WSL. Every target exits
non-zero on any failure; CI runs the template test and the examples on every
push.
 
The encoding is generated, not transcribed. `spec/gen_spec.py` emits the
tables in `docs/SPEC.md` from `spec/isa.json`, and `spec/conformance.py`
checks that source against the Python models. A change to the encoding that
isn't reflected everywhere is a build failure rather than a silent
inconsistency.
 
## Verification
 
Five adversarial layers, all of which must pass:
 
- **Cycle-exact lockstep.** The RTL and the Python model step together and are
  compared every cycle on every architectural register and FIFO operation, not
  just on final output. Seven programs, and five machines each against their
  own model.
- **Mutation.** Programs are corrupted one point at a time — wrong test code,
  wrong branch mode, shifted target, dropped action, wrong pin op — and the
  benchmarks must catch it. The gate fails on a score drop *and* on a mutant
  count drop, which catches a benchmark being quietly removed.
- **Random programs.** Generated programs reaching encoding paths no
  hand-written protocol exercises. This is what found the decode bugs mutation
  structurally cannot reach.
- **Directed tests.** The instruction-memory load path and the pin boundary,
  where the lockstep suites are blind because every program loads through the
  same path.
- **Formal proof.** Five properties quantified over the whole input space
  instead of sampled, each with a deliberate break that must make the proof
  fail. `make formal`, and it runs inside `make check`. This is what found
  three regions the specification left undefined, in input space no encoder
  emits and no other test reaches.
Timing is part of conformance: UART TX and USB require zero jitter, SPI and
I²C require every clock phase to meet its minimum, and the device models
inject phase offset and jitter rather than producing clock-aligned edges.
 
## Physical status

**The submission: 8x4 tiles, five machines, 45 MHz, through Tiny Tapeout's
stock flow.** `src/` is hardened by this repository's own GitHub Actions
(`tt-gds-action@ttihp27a`, `ihp-sg13cmos5l`) with the instruction memory in
flip-flops -- no macros, no custom power grid -- and Tiny Tapeout's precheck
and the gate-level run of `test/test.py` pass in the same CI.

| | |
|---|---|
| Setup, every corner | met: **+1.63 ns** slow (1.08 V, 125 °C), +9.15 typ, +12.09 fast |
| Hold | met, +0.108 ns worst |
| DRC (router, Magic) / LVS / antenna | 0 / 0 / 0 (KLayout DRC is run by precheck) |
| Utilization | 64.2%, 90,249 instances |

At 50 MHz the same design misses setup at the slow corner by 0.665 ns, which
the stock flow does not flag (it gates on the typical corner only); hence
45 MHz. Every protocol in the conformance set has substantial headroom at that
clock. Sources and every number: `docs/validation.md`, *signoff*.

**The alternative, measured: CFGMEM macros.** The instruction memory can
instead live in ten `CFGMEM_IHP16` latch macros, two per machine. Hardened
locally with Tiny Tapeout's 8x4 pin template, that layout is signoff-clean at
40 MHz (+2.99 ns slow corner), uses 46% of the die instead of 64%, and passes
Tiny Tapeout's precheck run locally -- but it needs the macro views and a
custom PDN step, so it is not what the CI builds. It is where the hardest
physical finding of the project lives:

![Five state machines and ten CFGMEM_IHP16 macros on the 6x4 die](docs/img/layout-5sm.png)

*The macro layout on the earlier 6x4 die, rendered from its signed-off GDS by
KLayout. The four horizontal bands across the upper half are the ten
instruction-memory macros, two per state machine, grouped into one block;
everything below them is the contiguous standard-cell region. Macros are
placed on the power-stripe grid -- see below for why that is not optional.*

![Metal4 power stripes and the ten macros](docs/img/pdn-macro-grid.png)

*The same layout with everything hidden except the Metal4 power stripes (red)
and the macro outlines (black): ten CFGMEM_IHP16 instances in three columns of
4, 4 and 2. Stripes run the full core height at 44.96 um pitch and pass
straight through the macros, because each macro's power pin columns are placed
to land on them. Off by 2.88 um and every stripe over a macro connects to
nothing.*

Two physical constraints are worth knowing before reproducing any of this.
Instruction-memory macros must be placed on the power-stripe grid, or the
entire power network is left without a source and signoff fails. And macros
cost more routing resource than their footprint suggests, because they block
three of the four metal layers beneath them while the fourth carries power —
area arithmetic overestimates how many fit. Both are documented in
`docs/SPEC.md` §14 and `pdn_test/README.md`.
 
## Known limits
 
Inter-pin skew is measured, by SDF back-annotated gate-level simulation of the
6x4 macro netlist at both corners (not yet repeated on the submitted 8x4 build): worst 0.707 ns, every pair passing with two
to three orders of magnitude of margin (`docs/skew-report.md`). That covers
output pins only. Setup and hold on the pins a machine *reads* — MISO, TDO, SDA
when the target drives it — has not been attempted. Phase independence has been
tested on inputs only. In the macro layout, of 622 max-fanout violations 320
are inside the vendored memory macro and outside this design's control; the
remaining 302 survived both available levers. The submitted build reports 20
max-slew violations at the slow corner, not yet analysed. `docs/SPEC.md` §16 is the
complete list.

**Die size.** The submission is 8×4, hardened by Tiny Tapeout's stock flow
and template. Five machines fill 64% of it with flip-flop instruction memory;
more machines were not attempted for the submission.

**SPI on hardware.** The FPGA JEDEC-ID read of a W25Q128JV passes in
simulation against our own flash model, but has not yet worked on the bench.
 
## License
 
Open source, as the competition requires. See `LICENSE`.