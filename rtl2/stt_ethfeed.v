// stt_ethfeed -- feeds one Ethernet frame through the SPEC 11.2 host byte
// port, fast enough for 10BASE-T, and repeats it.
//
// FPGA BRING-UP INFRASTRUCTURE. Not part of the ASIC submission.
//
// examples/eth10_tx.py consumes one byte every 32 clocks (8 bits x 4 clocks)
// for the whole frame, and ends the frame the moment its TX FIFO is empty at
// a byte boundary. So the feeder must stay ahead: it issues write frames
// back to back (16 clocks + GAP + 1), never reads, and retries a byte the
// chip reports as dropped (tx_full = 1 means exactly that, SPEC 11.2).
// Writes start as soon as the loader is done; the program starts the frame on
// its next 1 ms tick, by which time the FIFO is full. EVERY clocks after the
// last byte is accepted, it sends the frame again.
//
// The frame timing and the reply alignment are stt_hostread's, which has run
// on hardware: the reply bit for the step just presented arrives with the
// same edge, and the status is read once the frame and its gap are over.
`default_nettype none
module stt_ethfeed #(
    parameter integer N   = 64,          // frame bytes, preamble to FCS
    parameter integer GAP = 2            // idle clocks between write frames
) (
    input  wire           clk,
    input  wire           rst_n,
    input  wire           start,          // hold high once the loader is done
    input  wire [2:0]     sel,            // machine whose TX FIFO to feed
    input  wire [N*8-1:0] frame,          // byte 0 in bits 7:0
    input  wire [31:0]    every,          // clocks between frames
    input  wire           dout,           // the host port's data-out pin
    output wire           stb,
    output wire           din,
    output reg  [31:0]    frames_sent,
    output reg  [31:0]    retries
);
    reg [4:0]  cnt;
    reg        active;
    reg [15:0] resp;
    reg [7:0]  gapc;
    reg [10:0] wi;
    reg        sending;
    reg [31:0] waitc;

    wire [7:0]  byte_now = frame[wi * 8 +: 8];
    wire [15:0] word     = {sel, 1'b1, byte_now, 4'h0};
    assign stb = active;
    assign din = word[15 - cnt[3:0]];

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            cnt <= 5'd0; active <= 1'b0; resp <= 16'd0; gapc <= 8'd0;
            wi <= 11'd0; sending <= 1'b1; waitc <= 32'd0;
            frames_sent <= 32'd0; retries <= 32'd0;
        end else if (!start) begin
            active <= 1'b0; cnt <= 5'd0; gapc <= 8'd0;
        end else if (active) begin
            resp <= {resp[14:0], dout};
            if (cnt == 5'd15) begin
                active <= 1'b0; cnt <= 5'd0; gapc <= GAP[7:0];
            end else begin
                cnt <= cnt + 5'd1;
            end
        end else if (gapc != 8'd0) begin
            gapc <= gapc - 8'd1;
            if (gapc == 8'd1) begin
                if (resp[2]) begin
                    retries <= retries + 32'd1;     // dropped: send it again
                end else if (wi == N[10:0] - 11'd1) begin
                    wi <= 11'd0;
                    sending <= 1'b0;
                    waitc <= every;
                    frames_sent <= frames_sent + 32'd1;
                end else begin
                    wi <= wi + 11'd1;
                end
            end
        end else if (sending) begin
            active <= 1'b1;
            cnt    <= 5'd0;
        end else if (waitc != 32'd0) begin
            waitc <= waitc - 32'd1;
        end else begin
            sending <= 1'b1;
        end
    end
endmodule
`default_nettype wire
