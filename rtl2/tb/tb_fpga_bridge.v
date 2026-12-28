// UART bridge over a SPEC 9.1 link, on the FPGA wrapper, in simulation.
//
// FPGA bring-up only, not part of the ASIC submission.
//
// Machine 0 runs the reference uart_rx, machine 1 the reference uart_tx with
// link_in = 1. Nothing relays between them: no host port is assigned, and
// stt_hostread is idle. A byte that comes out of the TX pin can only have got
// there through the link.
//
// The testbench plays the PC side of a USB-serial adapter, in REAL TIME, not
// in clock cycles: it drives the RX pin at STT_ROM_BAUD_IN with bit boundaries
// at exact multiples of 1e9/baud ns, and decodes the TX pin at
// STT_ROM_BAUD_OUT the same way. So a period the generator got wrong shows up
// here as it would on a terminal, not as agreement with a number copied from
// the ROM.
//
// Two checks:
//   bytes   what comes out equals what went in, every byte, back to back;
//           machine 0's rx_ovf stays 0 (the link never dropped one).
//   edges   every TX edge is measured against the ideal grid t0 + k * bit,
//           where t0 is that frame's start edge. SPEC 8.4.1 says the error is
//           bounded and does not grow with k. With the fractional period it
//           must stay within EDGE_LIMIT clock cycles on every bit of every
//           frame. With --no-frac (EXPECT_EXACT = 0) the testbench instead
//           requires that it does NOT -- that integer rounding visibly
//           accumulates -- so the comparison the feature exists for is a
//           checked result, not a claim.
`timescale 1ns/1ps
`default_nettype none

module tb_fpga_bridge;
  `include "stt_rom.vh"

  parameter integer EXPECT_EXACT = 1;
  parameter real    EDGE_LIMIT   = 2.0;      // clk_sys cycles

  localparam real TCLK = 64.0;               // 15.625 MHz, fpga_sim_stubs

  reg clk = 0, btn = 0;
  wire led;
  wire [7:0] uo_out;
  wire [7:0] uio;

  always #4 clk = ~clk;                      // 125 MHz board clock

  stt_fpga_top dut (
    .clk(clk), .btn_raw(btn), .led_status(led), .uo_out(uo_out), .uio(uio)
  );

  // The adapter's TXD drives JB1. The chip must have released it.
  reg rx_line = 1'b1;
  assign uio[0] = rx_line;
  pullup (uio[1]); pullup (uio[2]); pullup (uio[3]); pullup (uio[4]);
  pullup (uio[5]); pullup (uio[6]); pullup (uio[7]);

  wire tx = uo_out[STT_ROM_BRIDGE_TX];

  real bit_in, bit_out;

  // ---- what the PC sends ---------------------------------------------------
  localparam integer NMSG = 18;
  reg [7:0] msg [0:NMSG-1];
  initial begin : fill
    integer k;
    reg [8*14-1:0] s;
    s = "Link 0->1 ok\r\n";
    for (k = 0; k < 14; k = k + 1) msg[k] = s[8*(13-k) +: 8];
    msg[14] = 8'h00; msg[15] = 8'hFF; msg[16] = 8'h55; msg[17] = 8'hC3;
  end

  // Back to back: one stop bit and straight into the next start bit, which is
  // the hardest case for the link's rate rule at equal rates.
  task send_all;
    integer n, k;
    real t0, tn;
    reg [9:0] fr;
    begin
      t0 = $realtime;
      for (n = 0; n < NMSG; n = n + 1) begin
        fr = {1'b1, msg[n], 1'b0};
        for (k = 0; k < 10; k = k + 1) begin
          rx_line = fr[k];
          tn = t0 + (n * 10 + k + 1) * bit_in;
          #(tn - $realtime);
        end
      end
      rx_line = 1'b1;
    end
  endtask

  // ---- what the PC receives ------------------------------------------------
  reg [7:0] got [0:63];
  integer got_n = 0, frame_err = 0;
  reg     in_frame = 0;
  real    t_start, max_err, max_err_last;
  integer max_err_bit;

  initial begin : rx_side
    integer k;
    reg [9:0] fr;
    @(posedge dut.ldr_done);
    forever begin
      @(negedge tx);
      t_start = $realtime;
      in_frame = 1;
      for (k = 0; k < 10; k = k + 1) begin
        #(t_start + (k + 0.5) * bit_out - $realtime);
        fr[k] = tx;
      end
      in_frame = 0;
      if (fr[0] !== 1'b0 || fr[9] !== 1'b1) frame_err = frame_err + 1;
      if (got_n < 64) got[got_n] = fr[8:1];
      got_n = got_n + 1;
    end
  end

  // Every edge inside a frame, against the ideal grid from that frame's start.
  always @(tx) begin : edges
    real rel, e;
    integer n;
    if (in_frame && $realtime > t_start) begin
      rel = $realtime - t_start;
      n = $rtoi(rel / bit_out + 0.5);
      e = rel - n * bit_out;
      if (e < 0) e = -e;
      if (e > max_err) begin
        max_err = e;
        max_err_bit = n;
      end
    end
  end

  task wait_cycles(input integer n);
    integer k;
    begin for (k = 0; k < n; k = k + 1) @(posedge dut.clk_sys); end
  endtask

  integer errors = 0, i;
  initial begin
    max_err = 0.0; max_err_bit = 0;
    if (STT_ROM_IS_BRIDGE != 1 || STT_ROM_NSM != 2) begin
      $display("FAIL: ROM is not a 2-machine uart_bridge. Regenerate: --program uart_bridge --nsm 2");
      $finish;
    end
    bit_in  = 1.0e9 / STT_ROM_BAUD_IN;
    bit_out = 1.0e9 / STT_ROM_BAUD_OUT;
    $display("=== UART bridge over a link: %0d baud in, %0d baud out ===",
             STT_ROM_BAUD_IN, STT_ROM_BAUD_OUT);
    $display("  bit in %.3f ns = %.3f clocks, bit out %.3f ns = %.3f clocks",
             bit_in, bit_in / TCLK, bit_out, bit_out / TCLK);

    i = 0;
    while (dut.ldr_done !== 1'b1 && i < 400000) begin
      @(posedge dut.clk_sys);
      i = i + 1;
    end
    if (dut.ldr_done !== 1'b1) begin
      $display("FAIL: loader never finished");
      $finish;
    end
    wait_cycles(8);
    $display("  loader done after %0d cycles; link_in = %b", i,
             dut.u_stt.u_chip.link_in);

    if (dut.u_stt.u_chip.link_in !== 2'b10) begin
      $display("  FAIL: link_in should be 10 (machine 1 linked)");
      errors = errors + 1;
    end
    if (dut.u_stt.u_chip.uio_oe[0] !== 1'b0) begin
      $display("  FAIL: uio_oe[0] = %b -- the chip drives the adapter's pin",
               dut.u_stt.u_chip.uio_oe[0]);
      errors = errors + 1;
    end
    if (tx !== 1'b1) begin
      $display("  FAIL: TX is %b at idle, should be 1", tx);
      errors = errors + 1;
    end

    send_all;
    // Let the last frame out: TX may lag by a frame or two.
    #(bit_out * 40);

    $display("");
    for (i = 0; i < got_n && i < 64; i = i + 1)
      if (i >= NMSG || got[i] !== msg[i])
        $display("  byte %0d: got 0x%02X expected 0x%02X  <-- WRONG", i,
                 got[i], i < NMSG ? msg[i] : 8'hxx);
    if (got_n != NMSG) begin
      $display("  FAIL: %0d bytes out, %0d in", got_n, NMSG);
      errors = errors + 1;
    end else begin
      for (i = 0; i < NMSG; i = i + 1)
        if (got[i] !== msg[i]) errors = errors + 1;
      if (errors == 0)
        $display("  bytes: all %0d through, in order, back to back", NMSG);
    end
    if (frame_err != 0) begin
      $display("  FAIL: %0d frame(s) with a bad start or stop bit", frame_err);
      errors = errors + 1;
    end
    if (dut.u_stt.u_chip.dbg_rx_ovf[0] !== 1'b0) begin
      $display("  FAIL: machine 0 rx_ovf set -- the link dropped a byte");
      errors = errors + 1;
    end
    if (dut.u_stt.u_chip.dbg_rx_ovf[1] !== 1'b0 ||
        dut.u_stt.u_chip.dbg_tx_unf !== 2'b00) begin
      $display("  FAIL: unexpected sticky flag: rx_ovf=%b tx_unf=%b",
               dut.u_stt.u_chip.dbg_rx_ovf, dut.u_stt.u_chip.dbg_tx_unf);
      errors = errors + 1;
    end

    $display("  edges: worst %.1f ns = %.2f clocks = %.1f%% of a bit, at bit %0d",
             max_err, max_err / TCLK, 100.0 * max_err / bit_out, max_err_bit);
    if (EXPECT_EXACT) begin
      if (max_err > EDGE_LIMIT * TCLK + 0.01) begin
        $display("  FAIL: an edge is more than %.1f clocks off the ideal grid",
                 EDGE_LIMIT);
        errors = errors + 1;
      end
    end else begin
      if (max_err <= EDGE_LIMIT * TCLK + 0.01) begin
        $display("  FAIL: integer periods were expected to drift past %.1f clocks and did not -- this comparison shows nothing",
                 EDGE_LIMIT);
        errors = errors + 1;
      end else
        $display("  (integer periods: drift past %.1f clocks, as expected)",
                 EDGE_LIMIT);
    end

    $display("");
    if (errors == 0) $display("PASS");
    else             $display("FAIL: %0d error(s)", errors);
    $finish;
  end
endmodule
`default_nettype wire
