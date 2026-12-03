create_clock -name sys50 -period 20.000 [get_ports {clk}]
create_generated_clock -name pixel50_25 -source [get_ports {clk}] -multiply_by 201 -divide_by 200 [get_pins {hdmi_pll/CLKOUT0}]
create_generated_clock -name hdmi251_25 -source [get_ports {clk}] -multiply_by 201 -divide_by 40 [get_pins {hdmi_pll/CLKOUT1}]
set_clock_groups -asynchronous -group [get_clocks {sys50}] -group [get_clocks {pixel50_25 hdmi251_25}]
# The serializer loads only at the phase established by the three-stage
# pixel strobe synchronizer, at least two DDR clocks into a stable word.
set_max_delay -from [get_clocks {pixel50_25}] -to [get_clocks {hdmi251_25}] 6.000
