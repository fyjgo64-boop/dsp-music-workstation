`timescale 1ns/1ps
module tb_audio_uart;
    localparam BIT_CYCLES=12;
    reg clk=0, rst=0, rx=1;
    always #10 clk = ~clk;
    wire [7:0] dsp_byte, observed;
    wire [10:0] dsp_length;
    wire first, incoming, last, waiting, active, outgoing, observed_valid;
    scope_config #(BIT_CYCLES) config_rx(clk,rst,rx,,,,,,,
                                        first,incoming,last,dsp_byte,dsp_length);
    audio_uart #(BIT_CYCLES) operation(clk,rst,first,incoming,last,dsp_byte,dsp_length,
                                       1'b1,waiting,active,outgoing);
    uart_rx #(BIT_CYCLES) decode(clk,rst,outgoing,observed,observed_valid);
    integer source, report, fixture, bit_index;
    always @(posedge clk)
        if (observed_valid) $fwrite(report,"%c",observed);
    task send;
        input [7:0] value;
        begin
            @(negedge clk); rx = 0;
            repeat (BIT_CYCLES) @(negedge clk);
            for (bit_index=0; bit_index<8; bit_index=bit_index+1) begin
                rx = value[bit_index];
                repeat (BIT_CYCLES) @(negedge clk);
            end
            rx = 1;
            repeat (BIT_CYCLES) @(negedge clk);
        end
    endtask
    initial begin
        source=$fopen("uart_requests.txt","r");
        report=$fopen("uart_replies.bin","wb");
        if (!source || !report) $fatal(1, "Cannot open serial fixtures.");
        repeat (15) @(negedge clk);
        rst=1;
        while ($fscanf(source,"%x",fixture)==1) begin
            if (fixture < 256) send(fixture[7:0]);
            else repeat (210000) @(negedge clk);
        end
        $fclose(report);
        $fclose(source);
        $finish;
    end
endmodule
