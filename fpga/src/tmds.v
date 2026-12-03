module scope_tmds_encode(
    input wire clk, rst_n, de,
    input wire [7:0] data,
    input wire [1:0] control,
    output reg [9:0] symbol
);
    function [3:0] ones;
        input [7:0] word;
        integer i;
        begin
            ones = 0;
            for (i = 0; i < 8; i = i + 1) ones = ones + word[i];
        end
    endfunction

    wire [3:0] count = ones(data);
    wire use_xor = count < 4 || (count == 4 && data[0]);
    wire [7:0] encoded;
    assign encoded[0] = data[0];
    genvar bit_number;
    generate for (bit_number = 1; bit_number < 8; bit_number = bit_number + 1) begin : transition
        assign encoded[bit_number] = encoded[bit_number-1] ^ data[bit_number] ^ !use_xor;
    end endgenerate
    reg [7:0] payload;
    reg xor_bit, active;
    reg [1:0] sync_word;
    reg signed [5:0] disparity;
    wire [3:0] payload_ones = ones(payload);
    wire signed [5:0] balance = $signed({1'b0, payload_ones, 1'b0}) - 6'sd8;
    always @(posedge clk) begin
        if (!rst_n) begin
            payload <= 0;
            xor_bit <= 0;
            active <= 0;
            sync_word <= 0;
            disparity <= 0;
            symbol <= 10'b1101010100;
        end else begin
            payload <= encoded;
            xor_bit <= use_xor;
            active <= de;
            sync_word <= control;
            if (!active) begin
                disparity <= 0;
                case (sync_word)
                    1: symbol <= 10'b0010101011;
                    2: symbol <= 10'b0101010100;
                    3: symbol <= 10'b1010101011;
                    default: symbol <= 10'b1101010100;
                endcase
            end else if (disparity == 0 || balance == 0) begin
                symbol <= {!xor_bit, xor_bit, xor_bit ? payload : ~payload};
                disparity <= disparity + (xor_bit ? balance : -balance);
            end else if (disparity[5] == balance[5]) begin
                symbol <= {1'b1, xor_bit, ~payload};
                disparity <= disparity - balance + (xor_bit ? 6'sd2 : 6'sd0);
            end else begin
                symbol <= {1'b0, xor_bit, payload};
                disparity <= disparity + balance - (xor_bit ? 6'sd0 : 6'sd2);
            end
        end
    end
endmodule

module scope_tmds_output(
    input wire bit_clk, load_symbol,
    input wire [9:0] symbol,
    output wire p, n
);
    wire [4:0] even_word = {symbol[8], symbol[6], symbol[4], symbol[2], symbol[0]};
    wire [4:0] odd_word = {symbol[9], symbol[7], symbol[5], symbol[3], symbol[1]};
    reg [4:0] even_bits = 0, odd_bits = 0;
    // Give the complementary leg its own final registers so the I/O inputs
    // do not depend on a serial-clock inverter in the routing fabric.
    (* keep = "true" *) reg [4:0] inverse_even = 31, inverse_odd = 31;
    always @(posedge bit_clk) begin
        if (load_symbol) begin
            even_bits <= even_word;
            odd_bits <= odd_word;
            inverse_even <= ~even_word;
            inverse_odd <= ~odd_word;
        end else begin
            even_bits <= {1'b0, even_bits[4:1]};
            odd_bits <= {1'b0, odd_bits[4:1]};
            inverse_even <= {1'b1, inverse_even[4:1]};
            inverse_odd <= {1'b1, inverse_odd[4:1]};
        end
    end
    ODDR positive(.Q0(p), .Q1(), .D0(even_bits[0]), .D1(odd_bits[0]), .TX(1'b0), .CLK(bit_clk));
    ODDR negative(.Q0(n), .Q1(), .D0(inverse_even[0]), .D1(inverse_odd[0]), .TX(1'b0), .CLK(bit_clk));
endmodule
