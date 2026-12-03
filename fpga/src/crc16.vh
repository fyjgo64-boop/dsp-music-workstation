function [15:0] crc16;
    input [15:0] previous;
    input [7:0] byte_in;
    integer i;
    reg [15:0] crc;
    begin
        crc = previous ^ {byte_in, 8'h00};
        for (i = 0; i < 8; i = i + 1)
            crc = (crc << 1) ^ (crc[15] ? 16'h1021 : 16'h0000);
        crc16 = crc;
    end
endfunction
