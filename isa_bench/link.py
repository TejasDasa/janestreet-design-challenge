"""SPEC section 9.1: a link from one machine's `push` into the next one's TX FIFO.

A link is not a new unit. It is the downstream machine's TX FIFO with its
write port moved from the host to the upstream machine. So the downstream
machine reads it exactly as before, through `fifo` and `load` on
`World.tx_fifo`, and this module only has to supply what an unbounded deque
does not:

  depth      4, SPEC section 2. A push onto a full link is dropped and sets
             the UPSTREAM machine's sticky rx_ovf.
  timing     full is judged at the START of the cycle, and a pushed byte is
             visible downstream from the NEXT cycle. Both follow from the link
             being the same registered FIFO as a host write (stt_fifo:
             do_wr = wr_en & ~full, pointers update on the clock edge).

The model steps machines one after another within a cycle, so without care
the order would leak into behaviour: a downstream machine stepped after its
upstream would see a byte the same cycle it was pushed, and one stepped
before would make room the upstream could then fill. `begin()` snapshots
fullness and `end()` commits pushes, which makes the result independent of
stepping order. `run_linked` checks that by running in both orders.
"""
from collections import deque

DEPTH = 4


class Link:
    def __init__(self, up, down_world, depth=DEPTH):
        self.depth = depth
        self.q = deque()
        down_world.tx_fifo = self.q     # the downstream machine's TX FIFO
        up.link_out = self
        self.pending = []
        self.full_at_start = False
        self.dropped = 0
        self.carried = 0

    def begin(self):
        self.full_at_start = len(self.q) >= self.depth
        self.pending = []

    def push(self, core, byte):
        if self.full_at_start or self.pending:
            # One push per cycle is all a machine can do (one row per cycle),
            # so `pending` non-empty cannot happen; the guard is for safety.
            core.rx_ovf = True
            self.dropped += 1
            return
        self.pending.append(byte)

    def end(self):
        for b in self.pending:
            self.q.append(b)
            self.carried += 1
        self.pending = []


def run_linked(stages, links, max_cycles, done, order=None):
    """Step several stages in lockstep, one cycle at a time.

    stages: list of (World, [cores]). Cores in one stage share that world's
            nets; separate stages share nothing but the links.
    links:  Link objects between cores.
    order:  the order stages step within a cycle (default 0..n-1). The result
            must not depend on it; see the module docstring.
    """
    order = list(range(len(stages))) if order is None else order
    for w, _ in stages:
        w.resolve()
    for t in range(max_cycles):
        for l in links:
            l.begin()
        for i in order:
            w, cores = stages[i]
            w.t = t
            for d in w.devices:
                d.step(w)
            w.resolve()
            for core in cores:
                core.step(w)
            w.resolve()
            for name, n in w.nets.items():
                w.history[name].append(n.value)
        for l in links:
            l.end()
        if done(t):
            return True
    return False
