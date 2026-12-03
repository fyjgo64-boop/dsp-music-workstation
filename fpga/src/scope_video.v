module scope_video_timing(
    input wire pixel_clk, rst_n,
    output reg [10:0] x,
    output reg [9:0] y,
    output wire active, hs, vs, blank_start
);
    assign active = x < 800 && y < 480;
    assign hs = !(x >= 840 && x < 968);
    assign vs = !(y >= 490 && y < 492);
    assign blank_start = x == 0 && y == 480;
    always @(posedge pixel_clk) begin
        if (!rst_n) begin
            x <= 0;
            y <= 0;
        end else if (x == 1055) begin
            x <= 0;
            y <= y == 524 ? 10'd0 : y + 1'b1;
        end else x <= x + 1'b1;
    end
endmodule

module scope_video_view(
    input wire pixel_clk, rst_n, active, hs, vs,
    input wire [10:0] x,
    input wire [9:0] y,
    input wire [31:0] sample,
    input wire captured, aligned, running, enabled,
    input wire [1:0] shape,
    input wire [19:0] frequency_bcd,
    input wire [8:0] trigger_column,
    output wire [8:0] display_column,
    output reg de_out, hs_out, vs_out,
    output reg [23:0] rgb
);
    // Delay coordinates one pixel to match synchronous waveform RAM.
    wire [10:0] column = x - 11'd128;
    assign display_column = column[9:1];
    reg [10:0] sx;
    reg [9:0] sy;
    reg state_de, state_hs, state_vs;
    reg glyph_de, glyph_hs, glyph_vs;
    reg [7:0] character, glyph_character;
    reg [3:0] gx, gy;
    reg [2:0] glyph_row_index, glyph_column;
    reg [23:0] background, foreground, glyph_bg, glyph_fg;
    wire [9:0] scope_y = sy - 10'd140;
    wire [10:0] trigger_line = 11'd128 + {1'b0, trigger_column, 1'b0};
    wire in_scope = sx >= 128 && sx < 1152 && sy >= 140 && sy < 588;
    wire signed [9:0] raw = $signed(sample[15:8]);
    wire signed [9:0] filtered = $signed(sample[31:24]);
    wire signed [9:0] raw_height = raw + (raw >>> 1);
    wire signed [9:0] filtered_height = filtered + (filtered >>> 1);
    wire [9:0] ay = 10'd224 - $unsigned(raw_height);
    wire [9:0] by = 10'd224 - $unsigned(filtered_height);
    reg [9:0] previous_a, previous_b;
    wire [9:0] start_a = sx == 128 ? ay : previous_a;
    wire [9:0] start_b = sx == 128 ? by : previous_b;

    `include "scope_font.vh"
    wire [4:0] glyph_pixels = glyph_row(glyph_character, glyph_row_index);
    wire lit = glyph_column < 5 && glyph_pixels[4 - glyph_column];
    wire [10:0] heading_x = sx - 11'd64;
    wire [10:0] legend_a = sx - 11'd736;
    wire [10:0] legend_b = sx - 11'd952;
    wire [10:0] state_x = sx - 11'd1040;
    wire [10:0] frequency_x = sx - 11'd432;
    wire [2:0] digit_index = frequency_x[6:4];
    wire [10:0] shape_x = sx - 11'd240;
    wire [63:0] shape_text = shape == 1 ? "SQUARE  " : shape == 2 ? "TRIANGLE" :
                             shape == 3 ? "SAWTOOTH" : "SINE    ";
    wire [31:0] status_text = !running ? "HOLD" : aligned ? "TRIG" : "SCAN";

    always @* begin
        background = 24'h101924;
        foreground = 24'hdce7f7;
        character = 8'h20;
        gx = 0;
        gy = 0;
        if (sy < 112 || sy >= 610) background = 24'h1a2939;
        if (in_scope) begin
            background = 24'h0c1520;
            if (scope_y[5:0] == 0 || sx[6:0] == 0) background = 24'h253748;
            if (scope_y == 224) background = 24'h455c70;
            if (captured && aligned && sx == trigger_line && !scope_y[2]) background = 24'hc79a49;
            if (captured && between(scope_y, start_a, ay)) background = 24'h77b3ff;
            if (captured && between(scope_y, start_b, by)) background = 24'h4ce5c4;
        end
        if (sy >= 48 && sy < 64) begin
            gy = sy[3:0];
            if (sx >= 64 && sx < 288) begin
                gx = heading_x[3:0];
                character = text_char("WAVEFORM SCOPE  ", heading_x[7:4]);
            end else if (sx >= 736 && sx < 912) begin
                gx = legend_a[3:0];
                character = text_char("CH A SOURCE     ", legend_a[7:4]);
                foreground = 24'h77b3ff;
            end else if (sx >= 952 && sx < 1144) begin
                gx = legend_b[3:0];
                character = text_char("CH B LOWPASS    ", legend_b[7:4]);
                foreground = 24'h4ce5c4;
            end
        end else if (sy >= 648 && sy < 664) begin
            gy = sy[3:0] - 4'd8;
            if (sx >= 64 && sx < 208) begin
                gx = heading_x[3:0];
                character = text_char("GENERATOR       ", heading_x[7:4]);
            end else if (sx >= 240 && sx < 368) begin
                gx = shape_x[3:0];
                character = enabled ? shape_text[(7-shape_x[6:4])*8 +: 8] :
                            text_char("OFF             ", shape_x[7:4]);
                foreground = 24'h77b3ff;
            end else if (sx >= 432 && sx < 560) begin
                gx = frequency_x[3:0];
                if (digit_index < 5)
                    character = 8'h30 + {4'b0, frequency_bcd[(4-digit_index)*4 +: 4]};
                else if (digit_index == 6) character = "H";
                else if (digit_index == 7) character = "Z";
            end else if (sx >= 1040 && sx < 1104) begin
                gx = state_x[3:0];
                character = status_text[(3-state_x[5:4])*8 +: 8];
                foreground = aligned ? 24'h4ce5c4 : 24'hdce7f7;
            end
        end
    end

    always @(posedge pixel_clk) begin
        if (!rst_n) begin
            sx <= 0; sy <= 0;
            state_de <= 0; state_hs <= 0; state_vs <= 0;
            glyph_de <= 0; glyph_hs <= 0; glyph_vs <= 0;
            de_out <= 0; hs_out <= 0; vs_out <= 0;
            previous_a <= 224; previous_b <= 224;
            glyph_character <= 0; glyph_row_index <= 0; glyph_column <= 0;
            glyph_bg <= 0; glyph_fg <= 0; rgb <= 0;
        end else begin
            sx <= x; sy <= y;
            state_de <= active; state_hs <= hs; state_vs <= vs;
            if (in_scope) begin
                previous_a <= ay;
                previous_b <= by;
            end
            glyph_character <= character;
            glyph_row_index <= gy[3:1];
            glyph_column <= gx[3:1];
            glyph_bg <= background;
            glyph_fg <= foreground;
            glyph_de <= state_de; glyph_hs <= state_hs; glyph_vs <= state_vs;
            rgb <= lit ? glyph_fg : glyph_bg;
            de_out <= glyph_de; hs_out <= glyph_hs; vs_out <= glyph_vs;
        end
    end

    function between;
        input [9:0] pixel, first, second;
        begin
            between = (pixel >= first && pixel <= second) || (pixel >= second && pixel <= first);
        end
    endfunction

    function [7:0] text_char;
        input [127:0] text_line;
        input [3:0] index;
        begin
            text_char = text_line[(15-index)*8 +: 8];
        end
    endfunction
endmodule

module scope_frequency_readout(
    input wire clk, rst_n, changed,
    input wire [31:0] phase_step,
    output reg [19:0] frequency_bcd
);
    wire [47:0] scaled = phase_step * 16'd50000 + 48'h000080000000;
    reg [15:0] hertz;
    reg [19:0] decimal_digits;
    reg [4:0] bits_left;
    wire [19:0] corrected;
    genvar i;
    generate for (i = 0; i < 5; i = i + 1) begin : digits
        wire [3:0] digit = decimal_digits[i*4 +: 4];
        assign corrected[i*4 +: 4] = digit >= 5 ? digit + 4'd3 : digit;
    end endgenerate
    always @(posedge clk) begin
        if (!rst_n) begin
            frequency_bcd <= 20'h00440;
            bits_left <= 0;
            decimal_digits <= 0;
            hertz <= 0;
        end else if (changed) begin
            hertz <= scaled[47:32];
            bits_left <= 16;
            decimal_digits <= 0;
        end else if (bits_left != 0) begin
            bits_left <= bits_left - 1'b1;
            hertz <= {hertz[14:0], 1'b0};
            decimal_digits <= {corrected[18:0], hertz[15]};
            if (bits_left == 1) frequency_bcd <= {corrected[18:0], hertz[15]};
        end
    end
endmodule
