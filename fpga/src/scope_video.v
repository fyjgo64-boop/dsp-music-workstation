module scope_video_timing(
    input wire pixel_clk, rst_n,
    output reg [10:0] x,
    output reg [9:0] y,
    output wire active, hs, vs, blank_start
);
    // EDID preferred mode: 1024x600 with 44/88/188 and 3/6/16 blanking.
    localparam H_ACTIVE = 1024, H_FRONT = 44, H_SYNC = 88, H_BACK = 188;
    localparam V_ACTIVE = 600, V_FRONT = 3, V_SYNC = 6, V_BACK = 16;
    localparam H_TOTAL = H_ACTIVE + H_FRONT + H_SYNC + H_BACK;
    localparam V_TOTAL = V_ACTIVE + V_FRONT + V_SYNC + V_BACK;
    assign active = x < H_ACTIVE && y < V_ACTIVE;
    assign hs = x >= H_ACTIVE + H_FRONT && x < H_ACTIVE + H_FRONT + H_SYNC;
    assign vs = !(y >= V_ACTIVE + V_FRONT && y < V_ACTIVE + V_FRONT + V_SYNC);
    assign blank_start = x == 0 && y == V_ACTIVE;
    always @(posedge pixel_clk) begin
        if (!rst_n) begin
            x <= 0;
            y <= 0;
        end else if (x == H_TOTAL - 1) begin
            x <= 0;
            y <= y == V_TOTAL - 1 ? 10'd0 : y + 1'b1;
        end else x <= x + 1'b1;
    end
endmodule

module scope_video_view(
    input wire pixel_clk, rst_n, active, hs, vs,
    input wire [10:0] x,
    input wire [9:0] y,
    input wire [31:0] sample,
    input wire captured, aligned, running, enabled,
    input wire [2:0] shape,
    input wire [19:0] frequency_bcd,
    input wire [8:0] trigger_column,
    output wire [8:0] display_column,
    output reg de_out, hs_out, vs_out,
    output reg [23:0] rgb
);
    localparam PLOT_LEFT = 32, PLOT_RIGHT = 992;
    localparam PLOT_TOP = 104, PLOT_BOTTOM = 512, PLOT_MID = 204;
    // The full set of 512 columns spans 960 native display pixels.
    localparam [10:0] PLOT_ORIGIN_X = PLOT_LEFT;
    wire [10:0] relative_x = x - PLOT_ORIGIN_X;
    wire [13:0] column = {relative_x, 3'b0} / 14'd15;
    assign display_column = (x >= PLOT_LEFT && x < PLOT_RIGHT) ? column[8:0] : 9'd0;
    // Delay coordinates one pixel to match synchronous waveform RAM.
    reg [10:0] sx;
    reg [9:0] sy;
    reg state_de, state_hs, state_vs;
    reg glyph_de, glyph_hs, glyph_vs;
    reg [7:0] character, glyph_character;
    reg [2:0] font_row, font_column;
    reg [2:0] glyph_row_index, glyph_column;
    reg [23:0] background, foreground, glyph_bg, glyph_fg;
    localparam [9:0] PLOT_ORIGIN_Y = PLOT_TOP, PLOT_MID_Y = PLOT_MID;
    wire [9:0] scope_y = sy - PLOT_ORIGIN_Y;
    wire [12:0] trigger_x_times_eight = {trigger_column, 4'b0} - {4'b0, trigger_column} + 13'd7;
    wire [10:0] trigger_line = PLOT_ORIGIN_X + {1'b0, trigger_x_times_eight[12:3]};
    wire in_scope = sx >= PLOT_LEFT && sx < PLOT_RIGHT && sy >= PLOT_TOP && sy < PLOT_BOTTOM;
    wire signed [9:0] raw = $signed(sample[15:8]);
    wire signed [9:0] filtered = $signed(sample[31:24]);
    wire signed [9:0] raw_height = raw + (raw >>> 1);
    wire signed [9:0] filtered_height = filtered + (filtered >>> 1);
    wire [9:0] ay = PLOT_MID_Y - $unsigned(raw_height);
    wire [9:0] by = PLOT_MID_Y - $unsigned(filtered_height);
    reg [9:0] previous_a, previous_b;
    wire [9:0] start_a = sx == PLOT_LEFT ? ay : previous_a;
    wire [9:0] start_b = sx == PLOT_LEFT ? by : previous_b;

    `include "scope_font.vh"
    wire [4:0] glyph_pixels = glyph_row(glyph_character, glyph_row_index);
    wire lit = glyph_column < 5 && glyph_pixels[4 - glyph_column];
    wire [10:0] heading_x = sx - 11'd32;
    wire [10:0] legend_a = sx - 11'd558;
    wire [10:0] legend_b = sx - 11'd790;
    wire [10:0] state_x = sx - 11'd920;
    wire [10:0] frequency_x = sx - 11'd352;
    wire [10:0] rate_x = sx - 11'd670;
    wire [9:0] title_y = sy - 10'd24;
    wire [9:0] legend_y = sy - 10'd33;
    wire [9:0] footer_y = sy - 10'd548;
    wire [2:0] digit_index = frequency_x[6:4];
    wire [10:0] shape_x = sx - 11'd192;
    wire [63:0] shape_text = shape == 1 ? "SQUARE  " : shape == 2 ? "TRIANGLE" :
                             shape == 3 ? "SAWTOOTH" : shape == 4 ? "FORMULA " : "SINE    ";
    wire [31:0] status_text = !running ? "HOLD" : aligned ? "TRIG" : "SCAN";

    always @* begin
        background = 24'h101924;
        foreground = 24'hdce7f7;
        character = 8'h20;
        font_column = 0;
        font_row = 0;
        if (sy < 84 || sy >= 532) background = 24'h1a2939;
        if (in_scope) begin
            background = 24'h0c1520;
            if (scope_y[5:0] == 6'd12 || sx == 152 || sx == 272 || sx == 392 || sx == 512 ||
                sx == 632 || sx == 752 || sx == 872) background = 24'h293d50;
            if (scope_y == PLOT_MID || sy == PLOT_TOP || sy == PLOT_BOTTOM - 1 ||
                sx == PLOT_LEFT || sx == PLOT_RIGHT - 1) background = 24'h455c70;
            if (captured && aligned && sx == trigger_line && !scope_y[2]) background = 24'hc79a49;
            if (captured && between(scope_y, start_a, ay)) background = 24'h77b3ff;
            if (captured && between(scope_y, start_b, by)) background = 24'h4ce5c4;
        end
        if (sy >= 24 && sy < 56 && sx >= 32 && sx < 480) begin
            font_row = title_y[4:2];
            font_column = heading_x[4:2];
            character = text_char("WAVEFORM SCOPE  ", heading_x[8:5]);
        end else if (sy >= 33 && sy < 49) begin
            font_row = legend_y[3:1];
            if (sx >= 558 && sx < 734) begin
                font_column = legend_a[3:1];
                character = text_char("CH A SOURCE     ", legend_a[7:4]);
                foreground = 24'h77b3ff;
            end else if (sx >= 790 && sx < 982) begin
                font_column = legend_b[3:1];
                character = text_char("CH B LOWPASS    ", legend_b[7:4]);
                foreground = 24'h4ce5c4;
            end
        end else if (sy >= 548 && sy < 564) begin
            font_row = footer_y[3:1];
            if (sx >= 32 && sx < 176) begin
                font_column = heading_x[3:1];
                character = text_char("GENERATOR       ", heading_x[7:4]);
            end else if (sx >= 192 && sx < 320) begin
                font_column = shape_x[3:1];
                character = enabled ? shape_text[(7-shape_x[6:4])*8 +: 8] :
                            text_char("OFF             ", shape_x[7:4]);
                foreground = 24'h77b3ff;
            end else if (sx >= 352 && sx < 480) begin
                font_column = frequency_x[3:1];
                if (digit_index < 5)
                    character = 8'h30 + {4'b0, frequency_bcd[(4-digit_index)*4 +: 4]};
                else if (digit_index == 6) character = "H";
                else if (digit_index == 7) character = "Z";
            end else if (sx >= 670 && sx < 782) begin
                font_column = rate_x[3:1];
                character = text_char("50K SPS         ", rate_x[7:4]);
                foreground = 24'hb2c4d6;
            end else if (sx >= 920 && sx < 984) begin
                font_column = state_x[3:1];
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
            previous_a <= PLOT_MID_Y; previous_b <= PLOT_MID_Y;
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
            glyph_row_index <= font_row;
            glyph_column <= font_column;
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
