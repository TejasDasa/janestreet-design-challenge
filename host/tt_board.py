"""Load and run an STT image on the Tiny Tapeout demo board.

MicroPython, on the demo board's RP2040/RP2350, using Tiny Tapeout's own
firmware (`ttboard`, github.com/TinyTapeout/tt-micropython-firmware). This file
is the thin layer between host/stt_host.py, which knows WHAT to put on the
pins every clock, and the board, which moves them. Copy three files to the
board's filesystem (e.g. with `mpremote cp`):

    tt_board.py  stt_host.py  image.json      (stt_build.py --emit writes the last two)

then, at the board's REPL:

    import tt_board
    b = tt_board.Board()               # select tt_um_stt, RP drives ui_in
    b.load_file("image.json")          # reset, load every machine, set run
    b.write_bytes()                    # optional: the image's host bytes, slow clock
    b.run()                            # free-running clock at the image's clock_hz

Two ways to run once loaded:

  run(hz)        The RP's PWM clocks the chip at full speed. The machines now
                 keep real protocol timing. The RP no longer clocks anything
                 itself, so it cannot use the host byte port at this point
                 (see "Limits" below).
  step_run(n)    The RP clocks the chip n times by hand and plays the host:
                 it streams the image's host bytes through the byte port and
                 drives any stimulus you give it, one clock at a time. Timing
                 in CLOCKS is exact, but each clock takes tens of microseconds,
                 so real-world timing is slowed down by that much. Use it to
                 debug a program on silicon, or for protocols whose other end
                 does not care about speed.

Limits, stated plainly:
  - The host byte port (SPEC 11.2) moves one bit per chip clock, so host bytes
    can only be exchanged while the RP is clocking by hand. A machine that
    consumes host bytes (e.g. examples/ws2812.py) emits them at hand-clock
    speed. Streaming host bytes at full speed needs an RP2040 PIO program that
    generates the clock and the strobe together; that is not written.
  - run() leaves ui_in driven by the RP (at the last values written). To
    feed a protocol from outside the board through the PMOD headers, switch
    the board to ASIC_MANUAL_INPUTS after loading (Tiny Tapeout's mode for
    "inputs come from outside").
  - Tested against the chip's RTL in simulation (test/test_board.py, with a
    stand-in for the `tt` object modelled on the firmware's source). It has
    not run on a real demo board or under real MicroPython, because no chip
    exists yet.
  - The RP does NOT release ui_in pins the machines read as inputs. In
    step_run() it drives them itself (that is what `stimulus` is for).

It never drives a uio pin while the chip could: uio[7:5] carry the machine
select during load (the chip's uio outputs are disabled until `run` is set,
SPEC 10), and the RP releases them before the pin-assignment chain, which is
the chain that sets `run`.
"""
import stt_host

PROJECT = "tt_um_stt"
SEL_PINS = 0xE0                               # uio[7:5], the machine select


class Board:
    def __init__(self, tt=None, project=PROJECT):
        if tt is None:
            from ttboard.demoboard import DemoBoard
            from ttboard.mode import RPMode
            tt = DemoBoard.get()
            tt.mode = RPMode.ASIC_RP_CONTROL     # RP drives ui_in and the clock
        self.tt = tt
        if project:
            getattr(tt.shuttle, project).enable()
        self.image = None
        self.clocks = 0
        self._oe = None
        self.uo = 0

    # -- one clock -----------------------------------------------------------
    def clock(self, ui, uio=0, uio_oe=0):
        """Apply ui_in, and uio_in on the pins in uio_oe; clock once; return
        uo_out as it stands after the clock."""
        tt = self.tt
        if uio_oe != self._oe:
            if uio_oe == 0:
                tt.uio_oe_pico.value = 0         # release before anything else
            tt.uio_in.value = uio
            tt.uio_oe_pico.value = uio_oe
            self._oe = uio_oe
        elif uio_oe:
            tt.uio_in.value = uio
        tt.ui_in.value = ui
        tt.clock_project_once()
        self.clocks += 1
        self.uo = int(tt.uo_out.value)
        return self.uo

    def _drive(self, gen, uio_oe_of=None):
        """Run one stt_host generator to completion, one clock per step.
        Returns the generator's return value."""
        try:
            ui, uio = next(gen)
            while True:
                oe = uio_oe_of(ui) if uio_oe_of else 0
                uo = self.clock(ui, uio, oe)
                ui, uio = gen.send(uo)
        except StopIteration as e:
            return e.value

    # -- reset and load ------------------------------------------------------
    def reset(self, clocks=5):
        tt = self.tt
        tt.clock_project_stop()
        tt.uio_oe_pico.value = 0
        self._oe = 0
        tt.ui_in.value = 0
        tt.reset_project(True)
        for _ in range(clocks):
            self.clock(0)
        tt.reset_project(False)
        self.clock(0)

    def load(self, image):
        """Reset the chip and load the image. Afterwards `run` is set and the
        machines are running, one clock per hand clock, until run() starts
        the fast clock. Returns the number of clocks the load took."""
        self.image = image
        self.reset()
        start = self.clocks
        released = [False]

        def oe(ui):
            # Drive the machine select until the pin-assignment chain starts
            # (ui_in[2], EN_SEL), then never again.
            if ui & (1 << stt_host.EN_SEL):
                released[0] = True
            return 0 if released[0] else SEL_PINS

        self.uo = self._drive(stt_host.load(image), oe) or self.uo
        return self.clocks - start

    def load_file(self, path="image.json"):
        import json
        with open(path) as f:
            return self.load(json.load(f))

    # -- the host byte port, by hand ----------------------------------------
    def write_bytes(self, image=None):
        """Push the image's host_bytes into the machines' TX FIFOs."""
        image = image or self.image
        if image.get("host") and image.get("host_bytes"):
            self.uo = self._drive(stt_host.write_bytes(image, self.uo)) or self.uo

    def read_bytes(self, k, n, image=None):
        """Pop up to n bytes from machine k's RX FIFO."""
        got, uo = self._drive(stt_host.read_bytes(image or self.image, k, n, self.uo))
        self.uo = uo
        return got

    # -- running -------------------------------------------------------------
    def run(self, hz=None):
        """Free-running clock: the machines run at full speed."""
        hz = int(hz or self.image["clock_hz"])
        return self.tt.clock_project_PWM(hz)

    def stop(self):
        self.tt.clock_project_stop()

    def step_run(self, cycles, stimulus=None, watch=None, host=True, device=None):
        """Clock `cycles` times by hand. Meanwhile, if `host`, write the
        image's host_bytes and read its host_read through the byte port.
        `stimulus(t)` may return {pin: level} for pins 0-7 (ui_in) and 8-15
        (uio). `device(t, uo_out)` is the same, but also sees uo_out as it
        stood after the previous clock: a stand-in for the far end that
        reacts to the chip. `watch` is {label: pin}; returns ({label: [level per clock]},
        {machine: bytes read}). Pins 0-7 in watch are uo_out, 8-15 are uio."""
        image = self.image
        hdr = image.get("host") if host else None
        hmask = ((1 << hdr["stb"]) | (1 << hdr["din"])) if hdr else 0
        session = self._session(image) if hdr else None
        started, rx = False, {}
        watch = watch or {}
        trace = {label: [] for label in watch}
        want_uio = any(p >= 8 for p in watch.values())
        uo = self.uo
        for t in range(cycles):
            ui = 0
            if session is not None:
                try:
                    ui, _ = session.send(uo) if started else next(session)
                    started = True
                except StopIteration as e:
                    rx, session = e.value or {}, None
                    ui = 0
            uio, oe = 0, 0
            drive = dict(stimulus(t)) if stimulus else {}
            if device:
                drive.update(device(t, uo))
            if drive:
                for pin, v in drive.items():
                    if pin < 8:
                        if not (hmask >> pin) & 1:
                            ui = (ui & ~(1 << pin)) | (int(v) << pin)
                    else:
                        uio |= int(v) << (pin - 8)
                        oe |= 1 << (pin - 8)
            uo = self.clock(ui, uio, oe)
            uio_lvl = int(self.tt.uio_out.value) if want_uio else 0
            for label, pin in watch.items():
                trace[label].append((uo >> pin) & 1 if pin < 8
                                    else (uio_lvl >> (pin - 8)) & 1)
        return trace, rx or getattr(self, "_rx", {})

    def _session(self, image):
        uo = self.uo
        if image.get("host_bytes"):
            uo = yield from stt_host.write_bytes(image, uo)
        # Filled as bytes arrive, so a session the cycle budget cuts short
        # (one draining a machine that never stops pushing) still reports them.
        rx = self._rx = {}
        for k, n in image.get("host_read", {}).items():
            rx[k] = []
            _, uo = yield from stt_host.read_bytes(image, int(k), n, uo, sink=rx[k])
        return rx
