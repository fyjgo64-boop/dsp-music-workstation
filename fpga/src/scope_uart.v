module uart_rx #(parameter CLKS_PER_BIT = 217)(
    input wire clk, rst_n, rx,
    output reg [7:0] data,
    output reg valid
);
    reg meta, synced;
    reg [3:0] position;
    reg [15:0] timer;
    always @(posedge clk) begin
        if (!rst_n) begin
            meta <= 1;
            synced <= 1;
            position <= 0;
            timer <= 0;
            valid <= 0;
            data <= 0;
        end else begin
            meta <= rx;
            synced <= meta;
            valid <= 0;
            if (position == 0) begin
                if (!synced) begin
                    timer <= CLKS_PER_BIT / 2 - 1;
                    position <= 1;
                end
            end else if (timer != 0) begin
                timer <= timer - 1'b1;
            end else begin
                timer <= CLKS_PER_BIT - 1;
                position <= position + 1'b1;
                if (position == 1 && synced) position <= 0;
                if (position >= 2 && position <= 9) data <= {synced, data[7:1]};
                if (position == 10) begin
                    valid <= synced;
                    position <= 0;
                end
            end
        end
    end
endmodule

module uart_tx #(parameter CLKS_PER_BIT = 217)(
    input wire clk, rst_n, valid,
    input wire [7:0] data,
    output wire tx, ready
);
    reg [15:0] timer;
    reg [3:0] bits_left;
    reg [9:0] word;
    assign ready = bits_left == 0;
    assign tx = word[0];
    always @(posedge clk) begin
        if (!rst_n) begin
            timer <= 0;
            bits_left <= 0;
            word <= 10'h3ff;
        end else if (ready) begin
            if (valid) begin
                word <= {1'b1, data, 1'b0};
                bits_left <= 10;
                timer <= CLKS_PER_BIT - 1;
            end
        end else if (timer != 0) begin
            timer <= timer - 1'b1;
        end else begin
            word <= {1'b1, word[9:1]};
            bits_left <= bits_left - 1'b1;
            timer <= CLKS_PER_BIT - 1;
        end
    end
endmodule

module scope_config #(parameter CLKS_PER_BIT = 217)(
    input wire clk, rst_n, rx,
    output reg [255:0] settings,
    output reg changed
);
    wire [7:0] byte_in;
    wire valid;
    uart_rx #(CLKS_PER_BIT) receiver(clk, rst_n, rx, byte_in, valid);

    `include "crc16.vh"
    reg [5:0] index;
    reg [255:0] body;
    reg [15:0] check;
    reg [7:0] low_byte;
    reg [18:0] idle;
    always @(posedge clk) begin
        if (!rst_n) begin
            settings <= {16'd0, 8'd0, 16'd128, 16'd0, 16'd500, 16'd5, 16'd164, 16'd13107,
                         16'd0, 8'd2, 16'd6633, 16'd32768, 16'd0, 16'd26214, 32'd37795712, 8'h0c, 8'd0};
            index <= 0;
            idle <= 0;
            check <= 16'hffff;
            body <= 0;
            low_byte <= 0;
            changed <= 0;
        end else begin
            changed <= 0;
            if (valid) begin
                idle <= 0;
                case (index)
                    0: if (byte_in == 8'ha9) index <= 1;
                    1: begin
                        if (byte_in == 8'h53) begin
                            check <= 16'hffff;
                            index <= 2;
                        end else if (byte_in != 8'ha9) index <= 0;
                    end
                    34: begin
                        low_byte <= byte_in;
                        index <= 35;
                    end
                    35: begin
                        if ({byte_in, low_byte} == check && body[119:112] != 0 && body[231:216] <= 9'd461) begin
                            settings <= body;
                            changed <= 1;
                        end
                        index <= 0;
                    end
                    default: begin
                        body <= {byte_in, body[255:8]};
                        check <= crc16(check, byte_in);
                        index <= index + 1'b1;
                    end
                endcase
            end else if (index != 0) begin
                idle <= idle + 1'b1;
                if (idle == 19'd499999) index <= 0;
            end
        end
    end
endmodule

module scope_report #(parameter CLKS_PER_BIT = 217, REPORT_INTERVAL = 2000000)(
    input wire clk, rst_n, bank, capture_valid, triggered, hpd, single_done,
    input wire [7:0] sequence_id, stride,
    input wire [15:0] capture_id,
    input wire [8:0] start_column, trigger_column,
    output reg busy, read_bank,
    output wire [8:0] read_column,
    input wire [31:0] read_sample,
    output wire tx
);
    `include "crc16.vh"
    reg [20:0] timer;
    reg [9:0] index;
    reg [15:0] check;
    reg [55:0] header;
    reg [8:0] offset_column;
    reg [7:0] next_byte;
    wire ready;
    wire [9:0] offset = index - 10'd9;
    assign read_column = offset_column + {offset[8:2], 2'b00};
    always @* begin
        case (index)
            0: next_byte = 8'h53;
            1: next_byte = 8'ha9;
            2: next_byte = header[7:0];
            3: next_byte = header[15:8];
            4: next_byte = header[23:16];
            5: next_byte = header[31:24];
            6: next_byte = header[39:32];
            7: next_byte = header[47:40];
            8: next_byte = header[55:48];
            521: next_byte = check[7:0];
            522: next_byte = check[15:8];
            default: begin
                if (!header[8]) next_byte = 0;
                else case (offset[1:0])
                    0: next_byte = read_sample[7:0];
                    1: next_byte = read_sample[15:8];
                    2: next_byte = read_sample[23:16];
                    3: next_byte = read_sample[31:24];
                endcase
            end
        endcase
    end
    uart_tx #(CLKS_PER_BIT) transmitter(clk, rst_n, busy, next_byte, tx, ready);

    always @(posedge clk) begin
        if (!rst_n) begin
            timer <= 0;
            index <= 0;
            check <= 16'hffff;
            header <= 0;
            busy <= 0;
            read_bank <= 0;
            offset_column <= 0;
        end else begin
            if (timer != 0) timer <= timer - 1'b1;
            if (!busy && timer == 0 && ready) begin
                header <= {7'b0, trigger_column, stride, capture_id, 4'b0, single_done, hpd,
                           triggered, capture_valid, sequence_id};
                read_bank <= bank;
                offset_column <= start_column;
                check <= 16'hffff;
                index <= 0;
                busy <= 1;
                timer <= REPORT_INTERVAL - 1;
            end else if (busy && ready) begin
                if (index >= 2 && index <= 520) check <= crc16(check, next_byte);
                if (index == 522) busy <= 0;
                else index <= index + 1'b1;
            end
        end
    end
endmodule
