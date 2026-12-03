#include <algorithm>

#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>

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

PYBIND11_MODULE(_fir_native, module) {
    module.doc() = "Native causal FIR with zero initial state";
    module.def("fir", &fir, py::arg("samples"), py::arg("coefficients"));
}
