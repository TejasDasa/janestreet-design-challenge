"""Host side of the chip: load an image, then talk to the host byte port.

Pure Python with no imports, so the same file runs under CPython (the RTL
testbench drives the chip with it) and under MicroPython on a board that
bit-bangs the Tiny Tapeout pins. It is written as generators so it does not
care what moves the pins:

    steps = load(image)
    uo = 0
    while True:
        try:
            ui_in, uio_in = steps.send(uo)   # what to apply before the clock
        except StopIteration:
            break
        apply(ui_in, uio_in); clock_once(); uo = read_uo_out()

Every `yield` is exactly one clock. What comes back from it is `uo_out` as
sampled after that clock. `test/test_load.py` is the adapter for the RTL
simulation; a board adapter is the same ten lines with real pins.

The image is what `scripts/stt_build.py --emit` writes (image.json):
  cfg_bits, sel_bits                 chain lengths
  machines: [{index, cfg, imem}]     hex strings, LSB is shifted first
  sel                                hex string, the pin-assignment chain
  host: {stb, din, dout} or None     ui_in pins for strobe/data, uo_out pin out
  host_bytes: {"k": [bytes]}         what to push into machine k's TX FIFO
"""

ROWS, ROW_W = 32, 32
LOG = None       # set to a list to record (sel, wr, data, rxdata, status) per frame
EN_IMEM, EN_CFG, EN_SEL, DATA_BIT = 0, 1, 2, 4      # ui_in, SPEC section 10


def _shift(uo, enable_bit, bits, nbits, sel, sets_run=False):
    """One chain, one bit per clock on ui_in[4], never while busy
    (uo_out[0]) is high. Returns uo_out after the last clock."""
    uio = sel << 5
    for i in range(nbits):
        while uo & 1:
            uo = yield (0, uio)
        uo = yield ((1 << enable_bit) | (((bits >> i) & 1) << DATA_BIT), uio)
    uo = yield (0, uio)
    # The last row is still being written back. The machine select must not
    # change until busy clears. After the pin assignment, though, `run` is set
    # and uo_out[0] belongs to the programs, so there is nothing to wait for.
    while not sets_run and (uo & 1):
        uo = yield (0, uio)
    return uo


def load(image, uo=0):
    """Load every machine in the image and set `run`. A generator: see above."""
    for m in image["machines"]:
        k = m["index"]
        # Change the select, then let a whole clock pass before the first
        # bit, so the select and the first bit never meet at one edge.
        uo = yield (0, k << 5)
        uo = yield from _shift(uo, EN_CFG, int(m["cfg"], 16),
                               image["cfg_bits"], k)
        uo = yield from _shift(uo, EN_IMEM, int(m["imem"], 16),
                               ROWS * ROW_W, k)
    uo = yield (0, 0)
    uo = yield from _shift(uo, EN_SEL, int(image["sel"], 16),
                           image["sel_bits"], 0, sets_run=True)
    return uo


def frame(host, sel, wr, data, uo=0):
    """One SPEC 11.2 transaction: 16 clocks, MSB first. Returns
    (rxdata, status, uo_out). status bits: 3 rx_ne, 2 tx_full, 1 rx_ovf,
    0 tx_unf -- all as they stood before this frame's own write and pop."""
    word = ((sel & 7) << 13) | ((wr & 1) << 12) | ((data & 0xFF) << 4)
    out = 0
    for k in range(16):
        # dout follows the chip's frame counter, not the clock edge: bit k is
        # already on the pin BEFORE the edge that shifts bit k in, so it is
        # read from the uo_out sampled after the previous clock.
        out = (out << 1) | ((uo >> host["dout"]) & 1)
        ui = (1 << host["stb"]) | (((word >> (15 - k)) & 1) << host["din"])
        uo = yield (ui, 0)
    uo = yield (0, 0)                           # strobe low between frames
    if LOG is not None:
        LOG.append((sel, wr, data, (out >> 4) & 0xFF, out & 0xF))
    return (out >> 4) & 0xFF, out & 0xF, uo


def write_bytes(image, uo=0):
    """Push every host byte to its machine, retrying any write that landed
    on a full TX FIFO (status tx_full = 1 means that write was dropped)."""
    host = image["host"]
    queues = {int(k): list(v) for k, v in image.get("host_bytes", {}).items()}
    while any(queues.values()):
        for k in sorted(queues):
            if not queues[k]:
                continue
            _, status, uo = yield from frame(host, k, 1, queues[k][0], uo)
            if not status & 0x4:
                queues[k].pop(0)
    return uo


def read_bytes(image, k, n, uo=0, max_frames=100000, sink=None):
    """Pop up to n bytes from machine k's RX FIFO. n <= 0 means keep reading
    for as long as the caller keeps clocking: a machine that pushes for ever
    has to be drained for ever, or its 4-deep FIFO overflows. `sink`, if
    given, is the list the bytes are appended to as they arrive, so a caller
    that stops early still has them."""
    got = sink if sink is not None else []
    frames = 0
    while True:
        if (n > 0 and len(got) >= n) or (n > 0 and frames >= max_frames):
            break
        frames += 1
        data, status, uo = yield from frame(image["host"], k, 0, 0, uo)
        if status & 0x8:
            got.append(data)
    return got, uo
