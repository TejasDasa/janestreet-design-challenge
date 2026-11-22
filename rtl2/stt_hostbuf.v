// stt_hostbuf -- one TX and one RX byte FIFO PER MACHINE.
//
// Per machine, not shared, and that is a correctness decision rather than a
// preference. The authoritative models give every SttCore its own World with its
// own tx_fifo and rx_fifo. A shared buffer with round-robin arbitration -- which
// is what rtl/stt_hostbuf.v does, and what docs/area-study.md priced -- means a
// machine's `push` silently fails to complete on a cycle it loses the arbiter,
// and SPEC section 8.1 forbids stalling to retry. The byte is lost, timing
// dependently, and cycle-exact lockstep against a per-machine model could not
// hold. The whole rtl2 verification strategy rests on that lockstep.
//
// The cost is real: at DEPTH 4 this is 5 x 2 x 4 x 8 = 320 storage flops plus
// pointers, against roughly 100 for a shared buffer. It buys determinism.
//
// LINKS (SPEC 9.1). link_in[g] moves TX FIFO g's write port from the host to
// machine g-1's push, and stops that push reaching machine g-1's own RX FIFO.
// It is a mux, not an arbiter: configuration picks exactly one writer, so no
// two writers can contend on a cycle (SPEC 8.1.1). A push the link drops on a
// full FIFO sets the UPSTREAM machine's rx_ovf, so that flag keeps meaning "a
// byte this machine pushed was lost", wherever the byte was headed. With
// link_in all zero this module is exactly what it was.
//
// The host side is brought out as ports. Giving the host actual PINS needs the
// iomux to reserve some, which output select code 15 is free to express (there
// are 15 drivers, 0..14) -- that is the next step, not this one.
`default_nettype none

module stt_hostbuf #(
    parameter NSM   = 5,
    parameter SR_W  = 8,
    parameter DEPTH = 4
) (
    input  wire                clk,
    input  wire                rst_n,

    // machine side
    output wire [NSM*SR_W-1:0] tx_data,     // head byte, per machine
    output wire [NSM-1:0]      tx_ne,       // the `fifo` test
    input  wire [NSM-1:0]      tx_pop,
    input  wire [NSM*SR_W-1:0] rx_data,
    input  wire [NSM-1:0]      rx_push,
    input  wire [NSM-1:0]      link_in,     // SPEC 9.1, per machine config

    // host side, one machine selected at a time
    input  wire [2:0]          host_sel,
    input  wire                host_tx_we,
    input  wire [SR_W-1:0]     host_tx_data,
    output wire                host_tx_full,
    input  wire                host_rx_re,
    output wire [SR_W-1:0]     host_rx_data,
    output wire                host_rx_ne,

    // sticky loss flags, per machine: a dropped push or a pop from empty
    output wire [NSM-1:0]      rx_ovf,
    output wire [NSM-1:0]      tx_unf
);

  wire [NSM-1:0] tx_full, tx_empty, rx_full, rx_empty;
  wire [NSM-1:0] tx_ovf_unused, rx_unf_unused;
  wire [NSM*SR_W-1:0] rx_out;
  wire [NSM-1:0] rx_fifo_ovf;
  reg  [NSM-1:0] link_drop_q;

  genvar g;
  generate
    for (g = 0; g < NSM; g = g + 1) begin : g_sm
      wire sel_g = (host_sel == g[2:0]);

      // The ring of SPEC 9.1: UP feeds g, g feeds DN.
      localparam integer UP = (g + NSM - 1) % NSM;
      localparam integer DN = (g + 1) % NSM;
      wire            tx_we = link_in[g] ? rx_push[UP] : (host_tx_we & sel_g);
      wire [SR_W-1:0] tx_wd = link_in[g] ? rx_data[UP*SR_W +: SR_W]
                                         : host_tx_data;

      // host (or, linked, the upstream machine) -> machine
      stt_fifo #(.WIDTH(SR_W), .DEPTH(DEPTH)) u_tx (
          .clk(clk), .rst_n(rst_n),
          .wr_en(tx_we), .wr_data(tx_wd),
          .rd_en(tx_pop[g]), .rd_data(tx_data[g*SR_W +: SR_W]),
          .empty(tx_empty[g]), .full(tx_full[g]),
          .ovf(tx_ovf_unused[g]), .unf(tx_unf[g])
      );

      // machine -> host
      stt_fifo #(.WIDTH(SR_W), .DEPTH(DEPTH)) u_rx (
          .clk(clk), .rst_n(rst_n),
          .wr_en(rx_push[g] & ~link_in[DN]), .wr_data(rx_data[g*SR_W +: SR_W]),
          .rd_en(host_rx_re & sel_g), .rd_data(rx_out[g*SR_W +: SR_W]),
          .empty(rx_empty[g]), .full(rx_full[g]),
          .ovf(rx_fifo_ovf[g]), .unf(rx_unf_unused[g])
      );

      // Sticky, cleared by reset only, like the FIFO's own flags. tx_full is
      // the downstream FIFO's start-of-cycle flag, the one its do_wr gates on.
      always @(posedge clk or negedge rst_n) begin
        if (!rst_n) link_drop_q[g] <= 1'b0;
        else if (rx_push[g] & link_in[DN] & tx_full[DN]) link_drop_q[g] <= 1'b1;
      end
      assign rx_ovf[g] = rx_fifo_ovf[g] | link_drop_q[g];

      assign tx_ne[g] = ~tx_empty[g];
    end
  endgenerate

  assign host_tx_full = tx_full[host_sel];
  assign host_rx_ne   = ~rx_empty[host_sel];
  assign host_rx_data = rx_out[host_sel*SR_W +: SR_W];

endmodule
`default_nettype wire
