module scope_generator #(parameter SAMPLE_DIVIDE = 1000)(
    input wire clk, rst_n,
    input wire [31:0] increment,
    input wire [2:0] shape,
    input wire enabled,
    input wire signed [15:0] amplitude, offset,
    input wire [15:0] duty, alpha,
    input wire signed [15:0] formula_value,
    output wire [9:0] formula_phase,
    output reg valid,
    output reg signed [15:0] raw, filtered
);
    reg [15:0] timer;
    reg [31:0] phase;
    reg [2:0] stage;
    reg signed [15:0] wave;
    reg signed [31:0] scaled;
    reg signed [31:0] filter_state;
    reg signed [32:0] delta;
    reg signed [49:0] correction;
    reg formula_sample;
    assign formula_phase = phase[31:22];
    wire [15:0] saw = {~phase[31], phase[30:16]};
    wire [15:0] triangle = phase[31] ? {phase[30], ~phase[29:15]} :
                                                   {~phase[30], phase[29:15]};

    `include "sine_quarter.vh"
    wire [8:0] lookup = phase[30] ? 9'd256 - {1'b0, phase[29:22]} : {1'b0, phase[29:22]};
    wire signed [15:0] positive_sine = $signed({1'b0, quarter_sine(lookup)});
    always @(posedge clk) begin
        if (!rst_n) begin
            timer <= 0;
            phase <= 0;
            stage <= 0;
            raw <= 0;
            filtered <= 0;
            valid <= 0;
            filter_state <= 0;
            formula_sample <= 0;
        end else begin
            valid <= 0;
            if (timer == SAMPLE_DIVIDE - 1) begin
                timer <= 0;
                phase <= phase + increment;
                formula_sample <= shape == 4;
                case (shape)
                    1: wave <= phase[31:16] < duty ? 16'sd32767 : -16'sd32767;
                    2: wave <= $signed(triangle);
                    3: wave <= $signed(saw);
                    4: wave <= formula_value;
                    default: wave <= phase[31] ? -positive_sine : positive_sine;
                endcase
                stage <= 1;
            end else timer <= timer + 1'b1;
            case (stage)
                1: begin
                    if (!enabled) scaled <= 0;
                    else if (formula_sample) scaled <= {wave[15], wave, 15'b0};
                    else scaled <= wave * amplitude;
                    stage <= 2;
                end
                2: begin
                    raw <= clip((scaled >>> 15) + (enabled && !formula_sample ? $signed(offset) : 32'sd0));
                    stage <= 3;
                end
                3: begin
                    delta <= $signed({raw[15], raw, 16'b0}) - $signed({filter_state[31], filter_state});
                    stage <= 4;
                end
                4: begin
                    correction <= delta * $signed({1'b0, alpha});
                    stage <= 5;
                end
                5: begin
                    filter_state <= filter_state + $signed(correction[46:15]);
                    stage <= 6;
                end
                6: begin
                    filtered <= filter_state[31:16];
                    valid <= 1;
                    stage <= 0;
                end
            endcase
        end
    end

    function signed [15:0] clip;
        input signed [31:0] value;
        begin
            if (value > 32767) clip = 16'sd32767;
            else if (value < -32767) clip = -16'sd32767;
            else clip = value[15:0];
        end
    endfunction
endmodule

module scope_capture(
    input wire clk, rst_n, sample_valid, running, changed, video_ack, report_busy, report_bank, event_in,
    input wire [1:0] sweep,
    input wire [7:0] stride,
    input wire [8:0] pre_columns,
    input wire [15:0] holdoff,
    input wire signed [15:0] raw, filtered,
    output wire write_enable,
    output wire [9:0] write_address,
    output wire [31:0] write_sample,
    output reg bank, ready, triggered, single_done,
    output reg [7:0] published_stride,
    output reg [8:0] published_start, published_trigger,
    output reg [15:0] capture_id
);
    reg [8:0] column, history, post_left, record_start;
    reg [7:0] skip;
    reg [15:0] waiting, hold_left;
    reg recording, was_triggered, pending_event;
    wire available = video_ack == bank && (!report_busy || report_bank == bank);
    wire can_capture = running && !single_done && !changed && available;
    wire [8:0] before_trigger = sweep == 3 ? 9'd0 : pre_columns;
    wire window_ready = history >= before_trigger;
    wire accepted = event_in && hold_left == 0 && can_capture && !recording && window_ready;
    wire matched = (pending_event || accepted) && sweep != 3;
    wire start = !recording && window_ready && (matched || sweep == 3 || (sweep == 0 && waiting >= 16'd5000));
    assign write_enable = sample_valid && can_capture && skip == 0;
    assign write_address = {~bank, column};
    assign write_sample = {filtered, raw};

    always @(posedge clk) begin
        if (!rst_n) begin
            bank <= 0;
            ready <= 0;
            triggered <= 0;
            single_done <= 0;
            capture_id <= 0;
            published_stride <= 2;
            published_start <= 0;
            published_trigger <= 0;
            column <= 0;
            skip <= 0;
            waiting <= 0;
            hold_left <= 0;
            history <= 0;
            post_left <= 0;
            record_start <= 0;
            recording <= 0;
            was_triggered <= 0;
            pending_event <= 0;
        end else begin
            if (changed || !running) begin
                recording <= 0;
                column <= 0;
                history <= 0;
                skip <= 0;
                waiting <= 0;
                hold_left <= 0;
                pending_event <= 0;
                single_done <= 0;
            end else begin
                if (accepted) pending_event <= 1;
                if (sample_valid && hold_left != 0) hold_left <= hold_left - 1'b1;
                if (sample_valid && can_capture) begin
                    if (!recording && window_ready && hold_left == 0 && waiting < 16'd5000)
                        waiting <= waiting + 1'b1;
                    if (write_enable) begin
                        skip <= stride - 1'b1;
                        column <= column + 1'b1;
                        if (history != 9'd511) history <= history + 1'b1;
                        if (start) begin
                            recording <= 1;
                            record_start <= column - before_trigger;
                            post_left <= 9'd511 - before_trigger;
                            was_triggered <= matched;
                            pending_event <= 0;
                            hold_left <= holdoff;
                        end else if (recording) begin
                            post_left <= post_left - 1'b1;
                            if (post_left == 1) begin
                                bank <= ~bank;
                                ready <= 1;
                                triggered <= was_triggered;
                                single_done <= sweep == 2;
                                published_stride <= stride;
                                published_start <= record_start;
                                published_trigger <= before_trigger;
                                capture_id <= capture_id + 1'b1;
                                recording <= 0;
                                column <= 0;
                                history <= 0;
                                waiting <= 0;
                                skip <= 0;
                            end
                        end
                    end else skip <= skip - 1'b1;
                    end
            end
        end
    end
endmodule

module scope_ram #(parameter ADDRESS_BITS = 10, DATA_BITS = 32)(
    input wire write_clk, enable,
    input wire [ADDRESS_BITS-1:0] write_address,
    input wire [DATA_BITS-1:0] data,
    input wire read_clk,
    input wire [ADDRESS_BITS-1:0] read_address,
    output reg [DATA_BITS-1:0] result
);
    reg [DATA_BITS-1:0] memory [0:(1 << ADDRESS_BITS)-1];
    always @(posedge write_clk) if (enable) memory[write_address] <= data;
    always @(posedge read_clk) result <= memory[read_address];
endmodule
