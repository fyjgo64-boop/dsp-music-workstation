#include <algorithm>
#include <cmath>

#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>

#include "scope_phase.h"

namespace py = pybind11;
using DoubleArray = py::array_t<double, py::array::c_style | py::array::forcecast>;

py::array_t<double> fir(const DoubleArray& samples, const DoubleArray& coefficients) {
    if (samples.ndim() != 2 || samples.shape(0) == 0 || samples.shape(1) == 0) {
        throw py::value_error("Samples must have shape (frames, channels).");
    }
    if (coefficients.ndim() != 1 || coefficients.shape(0) == 0) {
        throw py::value_error("Coefficients must be a nonempty 1-D vector.");
    }

    const py::ssize_t frames = samples.shape(0);
    const py::ssize_t channels = samples.shape(1);
    const py::ssize_t taps = coefficients.shape(0);
    auto out = py::array_t<double>({frames, channels});
    const auto input = samples.unchecked<2>();
    const auto h = coefficients.unchecked<1>();
    auto result = out.mutable_unchecked<2>();

    {
        py::gil_scoped_release unlocked;
        for (py::ssize_t frame = 0; frame < frames; ++frame) {
            const py::ssize_t active = std::min(frame + 1, taps);
            for (py::ssize_t channel = 0; channel < channels; ++channel) {
                double value = 0;
                for (py::ssize_t tap = 0; tap < active; ++tap) {
                    value += h(tap) * input(frame - tap, channel);
                }
                result(frame, channel) = value;
            }
        }
    }

    return out;
}

py::array_t<double> scope_block(int count, int waveform, double increment, double amplitude,
                               double offset, double duty, double alpha, double phase, double state) {
    if (count < 1 || !std::isfinite(increment) || !std::isfinite(phase) || !(duty >= 0 && duty <= 1)) {
        throw py::value_error("Invalid scope block size, phase or duty cycle.");
    }
    const auto step = scope_phase::wrap_ticks(increment);
    const auto duty_ticks = scope_phase::round_ticks(duty);
    auto phase_ticks = scope_phase::wrap_ticks(phase);
    auto out = py::array_t<double>({count, 2});
    double* output = out.mutable_data();
    py::gil_scoped_release unlocked;
    for (int sample = 0; sample < count; ++sample) {
        const double cycle = static_cast<double>(phase_ticks) / scope_phase::period;
        double raw;
        switch (waveform) {
            case 1: raw = phase_ticks < duty_ticks ? 1.0 : -1.0; break;
            case 2: raw = 1.0 - 4.0 * std::abs(cycle - 0.5); break;
            case 3: raw = 2.0 * cycle - 1.0; break;
            default: raw = std::sin(cycle * 6.283185307179586); break;
        }
        raw = std::clamp(raw * amplitude + offset, -1.0, 1.0);
        state += alpha * (raw - state);
        *output++ = raw;
        *output++ = state;
        phase_ticks += step;
        if (phase_ticks >= scope_phase::period) phase_ticks -= scope_phase::period;
    }
    return out;
}

py::array_t<double> scope_filter(const DoubleArray& samples, double alpha, double state) {
    if (samples.ndim() != 1 || samples.shape(0) == 0) {
        throw py::value_error("Scope samples must be a nonempty 1-D vector.");
    }
    const py::ssize_t count = samples.shape(0);
    auto out = py::array_t<double>({count, py::ssize_t{2}});
    const double* input = samples.data();
    double* output = out.mutable_data();
    py::gil_scoped_release unlocked;
    for (py::ssize_t sample = 0; sample < count; ++sample) {
        const double raw = input[sample];
        state += alpha * (raw - state);
        output[2 * sample] = raw;
        output[2 * sample + 1] = state;
    }
    return out;
}

PYBIND11_MODULE(_fir_native, module) {
    module.doc() = "Native causal FIR with zero initial state";
    module.def("fir", &fir, py::arg("samples"), py::arg("coefficients"));
    module.def("scope_block", &scope_block);
    module.def("scope_filter", &scope_filter);
}
