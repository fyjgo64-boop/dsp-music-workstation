module acg720_scope(
    input wire clk, uart_rx_pin, hdmi1_hpd,
    output wire uart_tx_pin, led, hdmi1_oe,
    output wire tmds_clk_p, tmds_clk_n,
    output wire [2:0] tmds_data_p, tmds_data_n
);
    reg [3:0] sys_reset = 0;
    always @(posedge clk) sys_reset <= {sys_reset[2:0], 1'b1};
    wire rst_n = sys_reset[3];
    wire locked, serial_clk, pclk;

    // The panel's EDID specifies a 50.25 MHz pixel clock. Use the same
    // 1256.25 MHz VCO for the pixel clock and its 251.25 MHz DDR clock.
    PLL hdmi_pll(.CLKIN(clk), .CLKOUT0(pclk), .CLKOUT1(serial_clk), .LOCK(locked), .CLKFB(1'b0),
                 .RESET(1'b0), .PLLPWD(1'b0), .RESET_I(1'b0), .RESET_O(1'b0),
                 .FBDSEL(6'b0), .IDSEL(6'b0), .MDSEL(7'b0), .MDSEL_FRAC(3'b0),
                 .ODSEL0(6'b0), .ODSEL0_FRAC(3'b0), .ODSEL1(6'b0), .ODSEL2(6'b0),
                 .ODSEL3(6'b0), .ODSEL4(6'b0), .ODSEL5(6'b0), .ODSEL6(6'b0),
                 .DT0(4'b0), .DT1(4'b0), .DT2(4'b0), .DT3(4'b0),
                 .ICPSEL(6'b0), .LPFRES(3'b0), .LPFCAP(2'b0),
                 .PSSEL(3'b0), .PSDIR(1'b0), .PSPULSE(1'b0), .ENCLK0(1'b1),
                 .ENCLK1(1'b1), .ENCLK2(1'b1), .ENCLK3(1'b1), .ENCLK4(1'b1),
                 .ENCLK5(1'b1), .ENCLK6(1'b1),
                 .SSCON(1'b0), .SSCPOL(1'b0), .SSCMDSEL(6'b0), .SSCMDSEL_FRAC(3'b0));
    defparam hdmi_pll.FCLKIN = "50";
    defparam hdmi_pll.IDIV_SEL = 1;
    defparam hdmi_pll.FBDIV_SEL = 1;
    defparam hdmi_pll.MDIV_SEL = 25;
    defparam hdmi_pll.MDIV_FRAC_SEL = 1;
    defparam hdmi_pll.ODIV0_SEL = 25;
    defparam hdmi_pll.ODIV1_SEL = 5;
    defparam hdmi_pll.CLKOUT0_EN = "TRUE";
    defparam hdmi_pll.CLKOUT1_EN = "TRUE";
    defparam hdmi_pll.CLKFB_SEL = "INTERNAL";
    reg [2:0] pixel_reset = 0;
    always @(posedge pclk or negedge locked) begin
        if (!locked) pixel_reset <= 0;
        else pixel_reset <= {pixel_reset[1:0], 1'b1};
    end
    wire pixel_ready = pixel_reset[2];
    assign hdmi1_oe = rst_n;
    assign led = locked;

    wire [255:0] settings;
    wire changed, formula_bank, formula_write;
    wire audio_start, audio_valid, audio_last, audio_waiting, audio_active, audio_tx, scope_active, scope_tx;
    wire [7:0] audio_byte;
    wire [10:0] audio_length;
    wire [10:0] formula_address;
    wire [15:0] formula_value, formula_sample;
    wire [9:0] formula_phase;
    scope_config #(25) parameters(clk, rst_n, uart_rx_pin, settings, changed,
                            formula_bank, formula_write, formula_address, formula_value,
                            audio_start, audio_valid, audio_last, audio_byte, audio_length);
    audio_uart #(25) processing(clk, rst_n, audio_start, audio_valid, audio_last, audio_byte, audio_length,
                               !scope_active, audio_waiting, audio_active, audio_tx);
    assign uart_tx_pin = audio_active ? audio_tx : scope_tx;
    scope_ram #(11, 16) formula_memory(clk, formula_write, formula_address, formula_value,
                                       clk, {formula_bank, formula_phase}, formula_sample);
    wire [7:0] sequence_id = settings[7:0];
    wire [2:0] shape = settings[12] ? 3'd4 : {1'b0, settings[9:8]};
    wire enabled = settings[10];
    wire running = settings[11];
    wire [1:0] sweep = settings[236:235];
    wire [31:0] phase_step = settings[47:16];
    wire [7:0] stride = settings[119:112];
    wire [19:0] frequency_bcd;
    scope_frequency_readout frequency(clk, rst_n, changed, phase_step, frequency_bcd);
    wire sample_valid;
    wire signed [15:0] raw, filtered;
    scope_generator generator(clk, rst_n, phase_step, shape, enabled, settings[63:48],
                              settings[79:64], settings[95:80], settings[111:96],
                              formula_sample, formula_phase, sample_valid, raw, filtered);
    wire bank, captured, triggered, report_busy, report_bank, write_enable, single_done, event_in;
    wire [9:0] write_address;
    wire [31:0] write_sample;
    wire [7:0] captured_stride;
    wire [8:0] captured_start, trigger_column;
    wire [15:0] capture_id;
    instrument_trigger detector(clk, rst_n, changed, sample_valid, settings[234:232],
                                settings[237] ? filtered : raw, settings[135:120], settings[151:136],
                                settings[167:152], settings[183:168], settings[199:184], event_in);
    reg hpd_meta, hpd;
    reg bank_ack_meta, bank_ack;
    reg [46:0] video_meta, video_sync, displayed;
    wire blank_start;
    always @(posedge clk) begin
        if (!rst_n) begin
            hpd_meta <= 0;
            hpd <= 0;
            bank_ack_meta <= 0;
            bank_ack <= 0;
        end else begin
            hpd_meta <= hdmi1_hpd;
            hpd <= hpd_meta;
            bank_ack_meta <= displayed[0];
            bank_ack <= bank_ack_meta;
        end
    end
    always @(posedge pclk) begin
        if (!pixel_ready) begin
            video_meta <= 0;
            video_sync <= 0;
            displayed <= 0;
        end else begin
            video_meta <= {shape[2], single_done, captured, trigger_column, captured_start,
                           frequency_bcd, shape[1:0], enabled, running, triggered, bank};
            video_sync <= video_meta;
            // Keep the same bank for a complete frame. Capture owns the other
            // bank only after both this acknowledgement and UART allow reuse.
            if (blank_start) displayed <= video_sync;
        end
    end
    scope_capture recorder(clk, rst_n, sample_valid, running, changed, bank_ack, report_busy,
                           report_bank, event_in, sweep, stride, settings[224:216], settings[215:200], raw, filtered,
                           write_enable, write_address, write_sample, bank, captured, triggered, single_done,
                           captured_stride, captured_start, trigger_column, capture_id);

    wire [8:0] display_column, report_column;
    wire [8:0] display_address = displayed[34:26] + display_column;
    wire [31:0] display_sample, report_sample;
    // Replicated RAM provides independent UART and HDMI read ports.
    scope_ram video_memory(clk, write_enable, write_address, write_sample,
                           pclk, {displayed[0], display_address}, display_sample);
    scope_ram report_memory(clk, write_enable, write_address, write_sample,
                            clk, {report_bank, report_column}, report_sample);
    scope_report #(25) telemetry(clk, rst_n, bank, captured, triggered, hpd, single_done, settings[12], sequence_id,
                           captured_stride, capture_id, captured_start, trigger_column, report_busy, report_bank, report_column,
                           report_sample, !audio_waiting && !audio_active, scope_tx, scope_active);

    wire [10:0] x;
    wire [9:0] y;
    wire active, hs, vs, video_de, video_hs, video_vs;
    wire [23:0] rgb;
    scope_video_timing timing(pclk, pixel_ready, x, y, active, hs, vs, blank_start);
    scope_video_view screen(pclk, pixel_ready, active, hs, vs, x, y, display_sample,
                            displayed[44], displayed[1], displayed[2] && !displayed[45], displayed[3],
                            {displayed[46], displayed[5:4]},
                            displayed[25:6], displayed[43:35], display_column, video_de, video_hs, video_vs, rgb);
    wire [9:0] blue, green, red;
    scope_tmds_encode blue_encoder(pclk, pixel_ready, video_de, rgb[7:0], {video_vs, video_hs}, blue);
    scope_tmds_encode green_encoder(pclk, pixel_ready, video_de, rgb[15:8], 2'b0, green);
    scope_tmds_encode red_encoder(pclk, pixel_ready, video_de, rgb[23:16], 2'b0, red);
    reg [9:0] blue_word = 10'b1101010100, green_word = 10'b1101010100, red_word = 10'b1101010100;
    reg pixel_epoch = 0;
    always @(negedge pclk) begin
        blue_word <= blue;
        green_word <= green;
        red_word <= red;
        pixel_epoch <= pixel_ready && !pixel_epoch;
    end
    // Align once after PLL lock. Two sampling edges put the load strobe near
    // the centre of the stable pixel word; both clocks then repeat at 5:1.
    reg [2:0] epoch_sync;
    reg [4:0] serial_phase;
    always @(posedge serial_clk or negedge locked) begin
        if (!locked) begin
            epoch_sync <= 0;
            serial_phase <= 0;
        end else begin
            epoch_sync <= {epoch_sync[1:0], pixel_epoch};
            if (serial_phase != 0) serial_phase <= {serial_phase[3:0], serial_phase[4]};
            else if (epoch_sync[1] != epoch_sync[2]) serial_phase <= 5'b00001;
        end
    end
    wire load_symbol = serial_phase[4];
    scope_tmds_output hclk(serial_clk, load_symbol, 10'b1111100000, tmds_clk_p, tmds_clk_n);
    scope_tmds_output hblue(serial_clk, load_symbol, blue_word, tmds_data_p[0], tmds_data_n[0]);
    scope_tmds_output hgreen(serial_clk, load_symbol, green_word, tmds_data_p[1], tmds_data_n[1]);
    scope_tmds_output hred(serial_clk, load_symbol, red_word, tmds_data_p[2], tmds_data_n[2]);
endmodule
