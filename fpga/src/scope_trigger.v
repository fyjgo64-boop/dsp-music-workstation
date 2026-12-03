module instrument_trigger(
    input wire clk, rst_n, changed, sample_valid,
    input wire [2:0] kind,
    input wire signed [15:0] sample, level, upper,
    input wire [15:0] hysteresis, pulse_min, pulse_max,
    output reg event_out
);
    reg known_low, known_high, state_low, state_high;
    reg pulse_on, cleared_upper;
    reg [15:0] width;
    wire signed [16:0] input_sample = {sample[15], sample};
    wire signed [16:0] hyster = {1'b0, hysteresis};
    wire signed [16:0] low_threshold = {level[15], level};
    wire signed [16:0] high_threshold = {upper[15], upper};
    wire above_low = input_sample >= low_threshold + hyster;
    wire below_low = input_sample <= low_threshold - hyster;
    wire above_high = input_sample >= high_threshold + hyster;
    wire below_high = input_sample <= high_threshold - hyster;
    wire new_low = above_low || (!below_low && state_low);
    wire new_high = above_high || (!below_high && state_high);
    wire rising = known_low && !state_low && new_low;
    wire falling = known_low && state_low && !new_low;
    wire previous_inside = state_low && !state_high;
    wire now_inside = new_low && !new_high;
    wire starts_pulse = kind == 6 ? falling : rising;
    wire ends_pulse = kind == 6 ? rising : falling;
    wire width_matches = pulse_on && width >= pulse_min && width <= pulse_max;

    always @(posedge clk) begin
        if (!rst_n || changed) begin
            known_low <= 0;
            known_high <= 0;
            state_low <= 0;
            state_high <= 0;
            pulse_on <= 0;
            cleared_upper <= 0;
            width <= 0;
            event_out <= 0;
        end else begin
            event_out <= 0;
            if (sample_valid) begin
                known_low <= known_low || above_low || below_low;
                known_high <= known_high || above_high || below_high;
                state_low <= new_low;
                state_high <= new_high;
                if (starts_pulse) begin
                    pulse_on <= 1;
                    width <= 1;
                    cleared_upper <= new_high;
                end else if (ends_pulse) begin
                    pulse_on <= 0;
                end else if (pulse_on) begin
                    if (width != 16'hffff) width <= width + 1'b1;
                    cleared_upper <= cleared_upper || new_high;
                end
                case (kind)
                    0: event_out <= rising;
                    1: event_out <= falling;
                    2: event_out <= rising || falling;
                    3: event_out <= known_low && known_high && !previous_inside && now_inside;
                    4: event_out <= known_low && known_high && previous_inside && !now_inside;
                    5, 6: event_out <= ends_pulse && width_matches;
                    7: event_out <= falling && width_matches && !cleared_upper && !new_high;
                endcase
            end
        end
    end
endmodule
