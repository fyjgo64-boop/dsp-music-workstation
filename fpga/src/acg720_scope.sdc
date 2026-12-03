create_clock -name sys50 -period 20.000 [get_ports {clk}]
create_generated_clock -name pixel33 -source [get_ports {clk}] -multiply_by 33 -divide_by 50 [get_pins {hdmi_pll/CLKOUT0}]
create_generated_clock -name hdmi165 -source [get_ports {clk}] -multiply_by 33 -divide_by 10 [get_pins {hdmi_pll/CLKOUT1}]
set_clock_groups -asynchronous -group [get_clocks {sys50}] -group [get_clocks {pixel33 hdmi165}]
