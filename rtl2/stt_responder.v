// stt_responder -- a device under test with a known response latency, for
// the latency-probe example on the FPGA.
//
// FPGA BRING-UP INFRASTRUCTURE. Not part of the ASIC submission.
//
// It reproduces examples/latency_probe.py's simulated device clock for clock:
// while REQ is high, ACK rises once REQ has been high for LAT[k] clocks, and
// both drop when REQ drops; k advances on each request. ECHO is REQ itself --
// on the bench, the jumper that lets the monitors see the request. Both are
// combinational from REQ and a counter, as the simulated device is a function
// of the outputs after the previous clock, so the probe's monitors must switch
// at exactly the deadlines the example's check() expects.
`default_nettype none
module stt_responder #(
    parameter integer N = 1
) (
    input  wire            clk,
    input  wire            rst_n,
    input  wire            start,
    input  wire            req,
    input  wire [N*16-1:0] lat,          // latency k in bits 16k+15:16k
    output wire            echo,
    output wire            ack
);
    reg [15:0] cnt;
    reg [7:0]  k;
    reg        req_q;
    wire [15:0] lat_k = lat[k * 16 +: 16];

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            cnt <= 16'd0; k <= 8'd0; req_q <= 1'b0;
        end else if (start) begin
            req_q <= req;
            if (!req)                cnt <= 16'd0;
            else if (cnt != 16'hFFFF) cnt <= cnt + 16'd1;
            if (req_q && !req && k != 8'hFF) k <= k + 8'd1;
        end
    end

    assign echo = start & req;
    assign ack  = start & req & (k < N) & (cnt >= lat_k);
endmodule
`default_nettype wire
