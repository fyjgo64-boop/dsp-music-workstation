cmake_minimum_required(VERSION 3.18)
project(dsp_workstation_fir LANGUAGES CXX)

set(PYBIND11_FINDPYTHON ON)
find_package(pybind11 CONFIG REQUIRED)
pybind11_add_module(_fir_native fir.cpp)
target_compile_features(_fir_native PRIVATE cxx_std_17)
install(TARGETS _fir_native LIBRARY DESTINATION dsp_workstation RUNTIME DESTINATION dsp_workstation)
