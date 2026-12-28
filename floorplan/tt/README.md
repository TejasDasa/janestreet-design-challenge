# Tiny Tapeout block templates (vendored)

`tt_block_<tiles>_pgvdd.def` is Tiny Tapeout's pin-placement template for an
`ihp-sg13cmos5l` project of that size: the die, and where every `ui_in`,
`uo_out`, `uio_*`, `clk`, `rst_n` and `ena` pin must sit. Precheck compares
the hardened GDS/LEF against it, so a layout built without it cannot be
submitted. Copied unmodified from
`TinyTapeout/tt-support-tools` `tech/ihp-sg13cmos5l/def/` (Apache-2.0) at the
commit in `SOURCE`. `gen_config.py` passes it as `FP_DEF_TEMPLATE`, exactly as
`tt-support-tools/librelane_utils.py` does for the stock flow.
