// PCM gain and complex spectral products. The J2 scope parser owns framing
// and routes each complete DSP request to this module.
module audio_uart #(parameter CLKS_PER_BIT = 25)(
    input wire clk, rst_n, rx_start, rx_valid, rx_last,
    input wire [7:0] rx_byte,
    input wire [10:0] rx_length,
    input wire allow_tx,
    output wire pending, active, tx
);
    `include "crc16.vh"
    localparam [3:0] IDLE=0, RECEIVE=1, READ_WORDS=2, MULTIPLY=3, SCALE=4,
                     SAVE_REAL=5, SAVE_IMAG=6, WAIT_TX=7, SEND=8, DRAIN=9;
    reg [3:0] state;
    reg [7:0] header [0:11];
    reg [31:0] input_words [0:351], output_words [0:351];
    reg [10:0] cursor, incoming_length, reply_length;
    reg [15:0] check;
    reg [7:0] crc_low;
    reg [23:0] word_bytes;
    wire [10:0] in_offset = cursor - 11'd12;
    wire [10:0] out_offset = cursor - 11'd16;
    wire [15:0] command = {header[8],header[9]};
    wire [15:0] points = {header[10],header[11]};
    wire complex_product = command == 1;
    wire [15:0] request_size = complex_product ? 16'd14 + (points << 4) : 16'd18 + (points << 2);
    wire last_data_byte = cursor == incoming_length - 11'd2;
    wire legal = {header[0],header[1],header[2],header[3]} == 32'h44535032 &&
                 points != 0 && ((command == 0 && points <= 350) || (command == 1 && points <= 88)) &&
                 {5'd0,incoming_length} == request_size;
    reg [8:0] sample_index, base;
    reg [2:0] read_step;
    reg signed [31:0] a, b, c, d, gain, real_sample, imag_sample;
    reg signed [63:0] ac, bd, ad, bc;
    wire signed [63:0] real_product = ac - bd, imag_product = ad + bc;
    reg [31:0] operand, response_word;
    reg [7:0] outgoing;
    wire tx_ready;
    assign pending = state == WAIT_TX;
    assign active = state == SEND || state == DRAIN;
    uart_tx #(CLKS_PER_BIT) transmitter(clk, rst_n, state == SEND, outgoing, tx, tx_ready);

    always @(posedge clk) begin
        if (state == RECEIVE && rx_valid && cursor >= 12 && cursor < incoming_length - 11'd2 &&
            in_offset[1:0] == 3)
            input_words[in_offset[10:2]] <= {rx_byte,word_bytes};
        operand <= input_words[base + {7'b0,read_step[1:0]}];
        if (state == SAVE_REAL)
            output_words[complex_product ? {sample_index[7:0],1'b0} : sample_index] <= real_sample;
        if (state == SAVE_IMAG)
            output_words[{sample_index[7:0],1'b1}] <= imag_sample;
        response_word <= output_words[out_offset[10:2]];
    end

    always @* begin
        case (cursor)
            0: outgoing = 8'h58;
            1: outgoing = 8'ha9;
            2: outgoing = reply_length[7:0];
            3: outgoing = {5'b0,reply_length[10:8]};
            default: begin
                if (cursor < 16) outgoing = header[cursor[3:0]-4'd4];
                else if (cursor == reply_length + 11'd2) outgoing = check[7:0];
                else if (cursor == reply_length + 11'd3) outgoing = check[15:8];
                else outgoing = response_word[out_offset[1:0]*8 +: 8];
            end
        endcase
    end

    always @(posedge clk) begin
        if (!rst_n) begin
            state <= IDLE;
            cursor <= 0;
            incoming_length <= 0;
            reply_length <= 0;
            check <= 16'hffff;
            word_bytes <= 0;
            sample_index <= 0;
            base <= 0;
            read_step <= 0;
        end else if (rx_start && (state == IDLE || state == RECEIVE)) begin
            state <= RECEIVE;
            incoming_length <= rx_length;
            cursor <= 0;
            check <= 16'hffff;
        end else begin
            case (state)
                RECEIVE: if (rx_valid) begin
                    cursor <= cursor + 1'b1;
                    if (rx_last) begin
                        if ({rx_byte,crc_low} == check && legal) begin
                            state <= READ_WORDS;
                            sample_index <= 0;
                            base <= 0;
                            read_step <= 0;
                            reply_length <= 11'd14 + (complex_product ? points[10:0] << 3 : points[10:0] << 2);
                        end else state <= IDLE;
                    end else if (last_data_byte) crc_low <= rx_byte;
                    else begin
                        check <= crc16(check, rx_byte);
                        if (cursor < 12) header[cursor[3:0]] <= rx_byte;
                        else word_bytes <= {rx_byte, word_bytes[23:8]};
                    end
                end
                READ_WORDS: begin
                    read_step <= read_step + 1'b1;
                    if (complex_product) begin
                        case (read_step)
                            1: a <= operand;
                            2: b <= operand;
                            3: c <= operand;
                            4: begin d <= operand; state <= MULTIPLY; end
                        endcase
                    end else if (sample_index == 0) begin
                        if (read_step == 1) gain <= operand;
                        if (read_step == 2) begin a <= operand; state <= MULTIPLY; end
                    end else if (read_step == 1) begin
                        a <= operand;
                        state <= MULTIPLY;
                    end
                end
                MULTIPLY: begin
                    ac <= a * (complex_product ? c : gain);
                    bd <= complex_product ? b * d : 64'sd0;
                    ad <= a * d;
                    bc <= b * c;
                    state <= SCALE;
                end
                SCALE: begin
                    real_sample <= real_product[59:28];
                    imag_sample <= imag_product[59:28];
                    state <= SAVE_REAL;
                end
                SAVE_REAL: begin
                    if (complex_product) state <= SAVE_IMAG;
                    else if ({7'b0,sample_index} + 16'd1 == points) state <= WAIT_TX;
                    else begin
                        state <= READ_WORDS;
                        base <= base + (sample_index == 0 ? 9'd2 : 9'd1);
                        sample_index <= sample_index + 1'b1;
                        read_step <= 0;
                    end
                end
                SAVE_IMAG: begin
                    if ({7'b0,sample_index} + 16'd1 == points) state <= WAIT_TX;
                    else begin
                        state <= READ_WORDS;
                        base <= base + 9'd4;
                        sample_index <= sample_index + 1'b1;
                        read_step <= 0;
                    end
                end
                WAIT_TX: if (allow_tx) begin
                    cursor <= 0;
                    check <= 16'hffff;
                    state <= SEND;
                end
                SEND: if (tx_ready) begin
                    if (cursor >= 4 && cursor < reply_length + 11'd2) check <= crc16(check, outgoing);
                    cursor <= cursor + 1'b1;
                    if (cursor == reply_length + 11'd3) state <= DRAIN;
                end
                DRAIN: if (tx_ready) state <= IDLE;
                default: state <= IDLE;
            endcase
        end
    end
endmodule
