`timescale 1ns/1ps

module tb_scope;
    localparam UART_BIT = 12;
    reg clk = 0, pixel_clk = 0, rst_n = 0, incoming = 1;
    always #10 clk = ~clk;
    always #7 pixel_clk = ~pixel_clk;
    wire [255:0] settings;
    wire changed, formula_bank, formula_write;
    wire [10:0] formula_address;
    wire [9:0] formula_phase;
    wire [15:0] formula_value, formula_sample;
    scope_config #(UART_BIT) config_rx(clk, rst_n, incoming, settings, changed,
                formula_bank, formula_write, formula_address, formula_value, , , , , );
    scope_ram #(11, 16) formula_memory(clk, formula_write, formula_address, formula_value,
                                      clk, {formula_bank, formula_phase}, formula_sample);
    wire [2:0] shape = settings[12] ? 3'd4 : {1'b0, settings[9:8]};
    wire [19:0] frequency;
    scope_frequency_readout readout(clk, rst_n, changed, settings[47:16], frequency);
    wire valid;
    wire signed [15:0] raw, filtered;
    scope_generator #(28) dds(clk, rst_n, settings[47:16], shape, settings[10],
                             settings[63:48], settings[79:64], settings[95:80], settings[111:96],
                             formula_sample, formula_phase, valid, raw, filtered);
    wire bank, captured, triggered, busy, read_bank, write_enable, outgoing, event_in, single_done;
    wire [9:0] write_address;
    wire [8:0] telemetry_column;
    wire [31:0] write_sample, telemetry_sample;
    wire [7:0] stride;
    wire [8:0] captured_start, captured_trigger;
    wire [15:0] capture_id;
    reg display_bank = 0, display_valid = 0;
    reg [8:0] display_start = 0;
    instrument_trigger detector(clk, rst_n, changed, valid, settings[234:232],
                                settings[237] ? filtered : raw, settings[135:120], settings[151:136],
                                settings[167:152], settings[183:168], settings[199:184], event_in);
    scope_capture capture(clk, rst_n, valid, settings[11], changed, display_bank, busy, read_bank, event_in,
                          settings[236:235], settings[119:112], settings[224:216], settings[215:200], raw, filtered,
                          write_enable, write_address, write_sample, bank, captured, triggered, single_done,
                          stride, captured_start, captured_trigger, capture_id);
    scope_ram uart_memory(clk, write_enable, write_address, write_sample,
                          clk, {read_bank, telemetry_column}, telemetry_sample);
    scope_report #(UART_BIT, 95000) report_tx(clk, rst_n, bank, captured, triggered, 1'b1, single_done, settings[12],
                          settings[7:0], stride, capture_id, captured_start, captured_trigger, busy, read_bank, telemetry_column,
                          telemetry_sample, 1'b1, outgoing, );
    wire [7:0] uart_byte;
    wire uart_valid;
    uart_rx #(UART_BIT) host_rx(clk, rst_n, outgoing, uart_byte, uart_valid);

    wire [10:0] x;
    wire [9:0] y;
    wire de, hs, vs, blank, pixel_de, pixel_hs, pixel_vs;
    wire [23:0] rgb;
    wire [8:0] display_column;
    wire [8:0] display_address = display_start + display_column;
    wire [31:0] display_sample;
    scope_ram video_memory(clk, write_enable, write_address, write_sample,
                           pixel_clk, {display_bank, display_address}, display_sample);
    scope_video_timing scan(pixel_clk, rst_n, x, y, de, hs, vs, blank);
    scope_video_view screen(pixel_clk, rst_n, de, hs, vs, x, y, display_sample,
                           display_valid, triggered, settings[11] && !single_done, settings[10], shape, frequency, captured_trigger,
                           display_column, pixel_de, pixel_hs, pixel_vs, rgb);

    reg [7:0] commands [0:71];
    reg [255:0] formula_config;
    reg saw_high, saw_low;
    integer trace_file, screen_file, i, frame = 0, pixels = 0, commits = 0;
    integer trace_bottom = 0, lower_visible = 0;
    integer scan_x = 0, scan_y = 0;
    reg finished_uart = 0, finished_video = 0;
    always @(posedge clk) begin
        if (uart_valid && !finished_uart) $fwrite(trace_file, "%c", uart_byte);
        if (changed) commits = commits + 1;
    end
    always @(posedge pixel_clk) begin
        if (rst_n) begin
            if (x != scan_x || y != scan_y || de !== (scan_x < 1024 && scan_y < 600) ||
                hs !== (scan_x >= 1068 && scan_x < 1156) || vs !== !(scan_y >= 603 && scan_y < 609))
                $fatal(1, "Panel scan timing or sync polarity mismatch");
            if (scan_x == 1343) begin
                scan_x = 0;
                scan_y = scan_y == 624 ? 0 : scan_y + 1;
            end else scan_x = scan_x + 1;
        end
        if (blank) begin
            display_bank <= bank;
            display_valid <= captured;
            display_start <= captured_start;
            frame <= frame + 1;
        end
        if (frame == 1 && pixel_de && !finished_video && y < 600) begin
            $fwrite(screen_file, "%c%c%c", rgb[23:16], rgb[15:8], rgb[7:0]);
            pixels = pixels + 1;
            if (rgb == 24'h77b3ff && y > 350 && y < 490) lower_visible = lower_visible + 1;
            if (rgb == 24'h77b3ff && y >= 500 && y < 512) trace_bottom = trace_bottom + 1;
            if (pixels == 1024 * 600) begin
                if (lower_visible < 200 || trace_bottom > 0) $fatal(1, "Negative samples clipped on screen");
                $fclose(screen_file);
                finished_video = 1;
            end
        end
    end

    task send;
        input [7:0] value;
        integer bit_index;
        begin
            @(negedge clk); incoming = 0;
            repeat (UART_BIT) @(negedge clk);
            for (bit_index = 0; bit_index < 8; bit_index = bit_index + 1) begin
                incoming = value[bit_index];
                repeat (UART_BIT) @(negedge clk);
            end
            incoming = 1;
            repeat (UART_BIT) @(negedge clk);
        end
    endtask

    `include "crc16.vh"
    task send_config;
        input [255:0] data;
        reg [15:0] check;
        integer slot;
        begin
            send(8'ha9);
            send(8'h53);
            check = 16'hffff;
            for (slot = 0; slot < 32; slot = slot + 1) begin
                send(data[slot*8 +: 8]);
                check = crc16(check, data[slot*8 +: 8]);
            end
            send(check[7:0]);
            send(check[15:8]);
        end
    endtask

    task send_formula;
        input [7:0] sequence_id;
        input corrupt;
        reg [15:0] check, point;
        integer slot;
        begin
            send(8'ha9);
            send(8'h57);
            send(sequence_id);
            check = crc16(16'hffff, sequence_id);
            for (slot = 0; slot < 1024; slot = slot + 1) begin
                point = corrupt ? 16'd0 : slot < 512 ? 16'd8192 : -16'sd4096;
                send(point[7:0]);
                send(point[15:8]);
                check = crc16(crc16(check, point[7:0]), point[15:8]);
            end
            send(check[7:0]);
            send(check[15:8] ^ {8{corrupt}});
        end
    endtask

    initial begin
        $readmemh("scope_config.hex", commands);
        trace_file = $fopen("scope_trace.bin", "wb");
        screen_file = $fopen("scope_screen.ppm", "wb");
        $fwrite(screen_file, "P6\n1024 600\n255\n");
        repeat (12) @(negedge clk);
        rst_n = 1;
        for (i = 0; i < 36; i = i + 1) send(commands[i]);
        if (commits != 0) $fatal(1, "Invalid CRC updated scope settings");
        for (i = 36; i < 72; i = i + 1) send(commands[i]);
        if (commits != 1 || settings[7:0] != 8'd77) $fatal(1, "UART update was not atomic");
        wait (captured && triggered);
        if (frequency != 20'h00375 || stride != 2 || captured_trigger != 128 || !single_done)
            $fatal(1, "Capture settings were decoded incorrectly");
        repeat (205000) @(posedge clk);
        finished_uart = 1;
        $fclose(trace_file);
        wait (finished_video);
        if (capture_id != 1) $fatal(1, "Single sweep published more than one record");
        formula_config = settings;
        formula_config[15:8] = 8'h34;
        formula_config[79:64] = 16'd5000;
        send_formula(8'd91, 0);
        formula_config[7:0] = 8'd90;
        send_config(formula_config);
        if (commits != 1 || formula_bank) $fatal(1, "Accepted a mismatched formula transaction");
        formula_config[7:0] = 8'd91;
        send_config(formula_config);
        if (commits != 2 || !formula_bank || !settings[12]) $fatal(1, "Formula bank did not activate");
        saw_high = 0;
        saw_low = 0;
        repeat (172) begin
            @(posedge valid);
            if (raw == 16'sd8192) saw_high = 1;
            if (raw == -16'sd4096) saw_low = 1;
        end
        if (!saw_high || !saw_low) $fatal(1, "Formula samples did not reach the DDS output unchanged");
        send_formula(8'd92, 1);
        formula_config[7:0] = 8'd92;
        send_config(formula_config);
        if (commits != 2 || !formula_bank) $fatal(1, "Accepted an invalid formula checksum");
        repeat (12) begin
            @(posedge valid);
            if (raw != 16'sd8192 && raw != -16'sd4096) $fatal(1, "Invalid upload changed the live signal");
        end
        $display("SCOPE_FORMULA_PASS points=1024 sequence=91");
        $display("SCOPE_RTL_PASS captures=%0d trigger=%0d pixels=%0d", capture_id, captured_trigger, pixels);
        $finish;
    end
    initial begin
        #50000000;
        $fatal(1, "Scope simulation timed out");
    end
endmodule
