// 10BASE-T transmit on the FPGA wrapper, in simulation.
//
// FPGA bring-up only, not part of the ASIC submission.
//
// The whole FPGA design -- stt_loader, stt_ethfeed and the chip -- runs from an
// eth10 ROM at a 40 MHz clk_sys (the board clock here is 320 MHz so that the
// clk_wiz_0 stub's fixed divide-by-8 gives 40). From the moment the loader
// finishes, TD+ (uo_out[0]) and TD- (uo_out[1]) are written to a file once
// per clk_sys cycle. run_fpga_eth.sh then judges that file with the same
// 10BASE-T receiver examples/eth10_tx.py uses on the model and the RTL --
// preamble, delimiter, CRC-32, every half-bit 50 or 100 ns, end-of-frame
// idle -- so the FPGA build is held to exactly the same standard.
`timescale 1ns/1ps
`default_nettype none

module tb_fpga_eth;
  `include "stt_rom.vh"

  parameter integer CLOCKS = 46000;          // > 1 ms tick + one frame
  parameter         TRACE  = "eth_trace.txt";

  reg clk = 0, btn = 0;
  wire led;
  wire [7:0] uo_out;
  wire [7:0] uio;

  always #1.5625 clk = ~clk;                 // 320 MHz board clock -> 40 MHz

  stt_fpga_top dut (
    .clk(clk), .btn_raw(btn), .led_status(led), .uo_out(uo_out), .uio(uio)
  );
  pullup (uio[0]); pullup (uio[1]); pullup (uio[2]); pullup (uio[3]);
  pullup (uio[4]); pullup (uio[5]); pullup (uio[6]); pullup (uio[7]);

  integer f, n = 0;
  initial begin
    if (STT_ROM_IS_ETH == 0) begin
      $display("FAIL: this testbench needs an eth10 ROM");
      $finish;
    end
    f = $fopen(TRACE, "w");
  end

  always @(posedge dut.clk_sys) begin
    if (dut.ldr_done) begin
      #1;                                     // past the edge
      $fwrite(f, "%b%b\n", uo_out[0], uo_out[1]);
      n = n + 1;
      if (n == CLOCKS) begin
        $fclose(f);
        $display("recorded %0d clocks; feeder: %0d frame(s) handed over, %0d retried writes",
                 n, dut.ef_frames, dut.ef_retries);
        $finish;
      end
    end
  end

  initial begin
    #20_000_000;
    $display("FAIL: timed out (loader never finished?)");
    $finish;
  end
endmodule
`default_nettype wire
