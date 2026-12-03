cd [file dirname [info script]]
open_project acg720_scope.gprj
set_option -top_module acg720_scope
set_option -verilog_std v2001
set_option -include_path {./src}
set_option -output_base_name acg720_scope
set_option -timing_driven 1
set_option -cst_warn_to_error 1
set_option -gen_text_timing_rpt 1
run all
