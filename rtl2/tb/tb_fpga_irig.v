// IRIG-B generator -> decoder on the FPGA wrapper, in simulation.
//
// FPGA bring-up only, not part of the ASIC submission.
//
// Under an irig_b ROM, machine 0 generates IRIG-B from symbol codes that
// stt_ethfeed streams in, and machine 1 (examples/irig_b.py's decoder) reads
// it back through uio[0]. This logs, in clk_sys cycles, every rising edge of
// the generated line (JA1), every rising edge of PPS (JA2) and every change
// of LOCK (JA3). run_fpga_irig.sh then checks that LOCK comes up after the
// first frame boundary and that every later frame start gets a PPS a fixed
// number of clocks after it, and nothing else does.
`timescale 1ns/1ps
`default_nettype none

module tb_fpga_irig;
  `include "stt_rom.vh"

  parameter integer CYCLES = 52_000_000;     // ~3.3 s at 15.625 MHz
  parameter         LOG    = "irig_events.txt";

  reg clk = 0, btn = 0;
  wire led;
  wire [7:0] uo_out;
  wire [7:0] uio;

  // The stub's divide ratio, cut to 2 so the board clock toggles 4x less:
  // 31.25 MHz in, 15.625 MHz clk_sys out, the frequency the ROM assumes.
  defparam dut.u_clk.DIV = 2;
  always #16 clk = ~clk;

  stt_fpga_top dut (
    .clk(clk), .btn_raw(btn), .led_status(led), .uo_out(uo_out), .uio(uio)
  );
  pullup (uio[2]); pullup (uio[3]); pullup (uio[4]);
  pullup (uio[5]); pullup (uio[6]); pullup (uio[7]);

  integer f, n = 0;
  reg g_q = 0, p_q = 0, l_q = 0;
  initial begin
    if (STT_ROM_IS_IRIG == 0) begin
      $display("FAIL: this testbench needs an irig_b ROM");
      $finish;
    end
    f = $fopen(LOG, "w");
  end

  always @(posedge dut.clk_sys) begin
    if (dut.ldr_done) begin
      #1;
      if (uo_out[0] && !g_q) $fwrite(f, "G %0d\n", n);
      if (uo_out[1] && !p_q) $fwrite(f, "P %0d\n", n);
      if (uo_out[2] != l_q)  $fwrite(f, "L %0d %0d\n", n, uo_out[2]);
      g_q = uo_out[0]; p_q = uo_out[1]; l_q = uo_out[2];
      n = n + 1;
      if (n == CYCLES) begin
        $fclose(f);
        $display("ran %0d clk_sys cycles; LED (LOCK) %0d", n, led);
        $finish;
      end
    end
  end
endmodule
`default_nettype wire
