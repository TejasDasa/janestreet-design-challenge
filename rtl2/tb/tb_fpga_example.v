// Any kit example on the FPGA wrapper, in simulation.
//
// FPGA bring-up only, not part of the ASIC submission.
//
// scripts/fpga_example_sim.py builds an example ROM (gen_fpga_rom.py --program
// example) and a stimulus file: one hex byte per clk_sys cycle for the uio
// pads, plus a mask of which pads the stimulus drives. From the moment the
// loader finishes, this replays the stimulus onto the Pmod JB pins and writes
// uo_out and the uio pad levels once per cycle. The script then runs the
// example's own check() on that record, so the FPGA build is judged exactly as
// the model and the RTL are.
`timescale 1ns/1ps
`default_nettype none

module tb_fpga_example;
  `include "stt_rom.vh"

  parameter integer CYCLES = 1000;
  parameter integer MASK   = 0;               // uio pads the stimulus drives
  parameter         STIM   = "stim.hex";
  parameter         TRACE  = "trace.txt";

  reg clk = 0, btn = 0;
  wire led;
  wire [7:0] uo_out;
  wire [7:0] uio;

  defparam dut.u_clk.DIV = 2;                 // 31.25 MHz board -> 15.625 MHz
  always #16 clk = ~clk;

  stt_fpga_top dut (
    .clk(clk), .btn_raw(btn), .led_status(led), .uo_out(uo_out), .uio(uio)
  );

  reg [7:0] stim_mem [0:CYCLES-1];
  reg [7:0] drive = 8'h00;
  genvar j;
  generate
    for (j = 0; j < 8; j = j + 1) begin : g_drv
      if ((MASK >> j) & 1) assign uio[j] = drive[j];
      else                 pullup (uio[j]);
    end
  endgenerate

  integer f, n = 0;
  initial begin
    $readmemh(STIM, stim_mem);
    f = $fopen(TRACE, "w");
  end

  always @(posedge dut.clk_sys) begin
    if (dut.ldr_done) begin
      #1;
      $fwrite(f, "%02x %02x\n", uo_out, uio);
      if (n < CYCLES) drive = stim_mem[n];
      n = n + 1;
      if (n == CYCLES) begin
        $fclose(f);
        $finish;
      end
    end
  end

  initial begin
    #60_000_000_000;
    $display("FAIL: timed out");
    $finish;
  end
endmodule
`default_nettype wire
