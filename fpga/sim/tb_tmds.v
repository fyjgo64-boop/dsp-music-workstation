`timescale 1ns/1ps

module tb_tmds;
    reg clk = 0, rst_n = 0, de = 0;
    reg [7:0] data = 0;
    reg [1:0] control = 0;
    wire [9:0] symbol;
    always #5 clk = ~clk;
    scope_tmds_encode encoder(clk, rst_n, de, data, control, symbol);

    function [7:0] decode;
        input [9:0] word;
        integer k;
        reg [7:0] payload;
        begin
            payload = word[9] ? ~word[7:0] : word[7:0];
            decode[0] = payload[0];
            for (k = 1; k < 8; k = k + 1)
                decode[k] = payload[k] ^ payload[k-1] ^ !word[8];
        end
    endfunction

    integer input_index, disparity = 0, bit_index;
    reg [7:0] expected;
    reg [39:0] controls = {10'b1010101011, 10'b0101010100, 10'b0010101011, 10'b1101010100};
    initial begin
        repeat (3) @(negedge clk);
        rst_n = 1;
        for (input_index = 0; input_index < 4; input_index = input_index + 1) begin
            control = input_index;
            repeat (2) @(negedge clk);
            if (symbol !== controls[input_index*10 +: 10]) $fatal(1, "Wrong TMDS control code");
        end
        de = 1;
        data = 0;
        @(negedge clk);
        for (input_index = 0; input_index < 1024; input_index = input_index + 1) begin
            expected = data;
            data = (input_index + 1) * 57;
            @(negedge clk);
            if (decode(symbol) !== expected) $fatal(1, "TMDS byte did not round trip");
            for (bit_index = 0; bit_index < 10; bit_index = bit_index + 1)
                disparity = disparity + (symbol[bit_index] ? 1 : -1);
            if (disparity < -8 || disparity > 8) $fatal(1, "TMDS running disparity out of range");
        end
        $display("TMDS_RTL_PASS 1024 pixels and 4 control codes");
        $finish;
    end
endmodule
