#include <cuda_runtime.h>

#include <cstdio>
#include <limits>
#include <memory>
#include <stdexcept>

#include "scope_phase.h"

namespace {
thread_local char error_message[256];

void check(cudaError_t result) {
    if (result != cudaSuccess) throw std::runtime_error(cudaGetErrorString(result));
}

template<class Action>
int attempt(Action action) noexcept {
    try {
        action();
        return 0;
    } catch (const std::exception& error) {
        std::snprintf(error_message, sizeof(error_message), "%s", error.what());
        return -1;
    }
}

class DeviceBuffer {
public:
    explicit DeviceBuffer(size_t count) : length(count) {
        check(cudaMalloc(reinterpret_cast<void**>(&data), count * sizeof(double)));
    }
    ~DeviceBuffer() { cudaFree(data); }
    DeviceBuffer(const DeviceBuffer&) = delete;
    DeviceBuffer& operator=(const DeviceBuffer&) = delete;

    double* data = nullptr;
    size_t length;
};

class Event {
public:
    Event() { check(cudaEventCreate(&handle)); }
    ~Event() { cudaEventDestroy(handle); }
    cudaEvent_t handle = nullptr;
};

class Stream {
public:
    explicit Stream(bool realtime) {
        int priority = 0;
        if (realtime) check(cudaDeviceGetStreamPriorityRange(nullptr, &priority));
        check(cudaStreamCreateWithPriority(&handle, cudaStreamNonBlocking, priority));
    }
    ~Stream() { cudaStreamDestroy(handle); }
    cudaStream_t handle = nullptr;
};

struct Scope {
    Stream stream{true};
    std::unique_ptr<DeviceBuffer> input;
    std::unique_ptr<DeviceBuffer> result;
};

struct FirBuffers {
    std::unique_ptr<DeviceBuffer> input;
    std::unique_ptr<DeviceBuffer> coefficients;
    std::unique_ptr<DeviceBuffer> result;
};

struct Fir {
    Stream stream{false};
    FirBuffers buffers;
};

void ensure_capacity(std::unique_ptr<DeviceBuffer>& buffer, size_t count) {
    if (!buffer || buffer->length < count) buffer = std::make_unique<DeviceBuffer>(count);
}

__global__ void fir_kernel(const double* x, const double* h, double* y,
                           size_t frames, int channels, int taps) {
    const size_t index = static_cast<size_t>(blockIdx.x) * blockDim.x + threadIdx.x;
    if (index >= frames * channels) return;
    const size_t frame = index / channels;
    const int active = frame < static_cast<size_t>(taps) ? static_cast<int>(frame + 1) : taps;
    double sum = 0;
    for (int tap = 0; tap < active; ++tap) {
        sum += h[tap] * x[index - static_cast<size_t>(tap) * channels];
    }
    y[index] = sum;
}

void run_fir(Fir& fir, const double* x, const double* h, double* y, size_t frames,
             int channels, int taps, int repeats, double* milliseconds) {
    constexpr int threads = 256;
    constexpr size_t max_values = std::numeric_limits<size_t>::max() / sizeof(double);
    if (!x || !h || !y || frames == 0 || channels < 1 || taps < 1 ||
        frames > max_values / channels || static_cast<size_t>(taps) > max_values ||
        repeats < 0 || (repeats > 0 && !milliseconds)) {
        throw std::invalid_argument("Invalid FIR buffers or dimensions.");
    }
    const size_t count = frames * channels;
    const size_t blocks = (count - 1) / threads + 1;
    if (blocks > std::numeric_limits<int>::max()) {
        throw std::invalid_argument("FIR block exceeds the CUDA grid limit.");
    }

    // Retain room for real-time blocks without holding a past export in VRAM.
    constexpr size_t cache_values = 64 * 1024;
    FirBuffers temporary;
    auto& buffers = count <= cache_values && static_cast<size_t>(taps) <= cache_values
        ? fir.buffers : temporary;
    ensure_capacity(buffers.input, count);
    ensure_capacity(buffers.coefficients, taps);
    ensure_capacity(buffers.result, count);
    const auto stream = fir.stream.handle;
    const size_t bytes = count * sizeof(double);
    auto launch = [&] {
        fir_kernel<<<static_cast<unsigned>(blocks), threads, 0, stream>>>(
            buffers.input->data, buffers.coefficients->data, buffers.result->data, frames, channels, taps);
        check(cudaGetLastError());
    };
    try {
        check(cudaMemcpyAsync(buffers.input->data, x, bytes, cudaMemcpyHostToDevice, stream));
        check(cudaMemcpyAsync(buffers.coefficients->data, h, taps * sizeof(double), cudaMemcpyHostToDevice, stream));
        launch();
        if (repeats) {
            check(cudaStreamSynchronize(stream));
            Event start, end;
            for (int i = 0; i < repeats; ++i) {
                check(cudaEventRecord(start.handle, stream));
                launch();
                check(cudaEventRecord(end.handle, stream));
                check(cudaEventSynchronize(end.handle));
                float time = 0;
                check(cudaEventElapsedTime(&time, start.handle, end.handle));
                milliseconds[i] = time;
            }
        }
        check(cudaMemcpyAsync(y, buffers.result->data, bytes, cudaMemcpyDeviceToHost, stream));
        check(cudaStreamSynchronize(stream));
    } catch (...) {
        cudaStreamSynchronize(stream);
        throw;
    }
}

__global__ void scope_kernel(double* output, const double* input, int count, int shape, scope_phase::Ticks increment,
                             double amplitude, double offset, scope_phase::Ticks duty, double alpha,
                             scope_phase::Ticks phase, double state) {
    const int lane = threadIdx.x;
    const int span = (count + blockDim.x - 1) / blockDim.x;
    const int first = lane * span;
    const int last = min(count, first + span);
    const double decay = 1 - alpha;
    __shared__ double gain[128], bias[128];
    double a = 1, b = 0;
    auto ticks = (phase + first * increment) % scope_phase::period;
    for (int i = first; i < last; ++i) {
        double x;
        if (input) {
            x = input[i];
        } else {
            const double position = static_cast<double>(ticks) / scope_phase::period;
            double wave;
            switch (shape) {
                case 1: wave = ticks < duty ? 1.0 : -1.0; break;
                case 2: wave = 1.0 - 4.0 * fabs(position - 0.5); break;
                case 3: wave = 2.0 * position - 1.0; break;
                default: wave = sin(position * 6.283185307179586); break;
            }
            x = fmax(-1.0, fmin(1.0, wave * amplitude + offset));
            ticks += increment;
            if (ticks >= scope_phase::period) ticks -= scope_phase::period;
        }
        output[2 * i] = x;
        a *= decay;
        b += alpha * (x - b);
    }
    gain[lane] = a;
    bias[lane] = b;
    __syncthreads();
    // Parallel prefix of the affine maps that carry filter state across groups.
    for (int step = 1; step < blockDim.x; step *= 2) {
        const double earlier_a = lane >= step ? gain[lane - step] : 1;
        const double earlier_b = lane >= step ? bias[lane - step] : 0;
        __syncthreads();
        const double old_a = a;
        a *= earlier_a;
        b += old_a * earlier_b;
        gain[lane] = a;
        bias[lane] = b;
        __syncthreads();
    }
    double y = lane == 0 ? state : gain[lane - 1] * state + bias[lane - 1];
    for (int i = first; i < last; ++i) {
        y += alpha * (output[2 * i] - y);
        output[2 * i + 1] = y;
    }
}

void run_scope(Scope& scope, double* output, const double* samples, int frames, int shape,
               double increment, double amplitude, double offset, double duty,
               double alpha, double phase, double state) {
    if (!output || frames < 1 || frames > 4096 || !std::isfinite(increment) || !std::isfinite(phase) ||
        !(duty >= 0 && duty <= 1)) {
        throw std::invalid_argument("Invalid scope block size, phase or duty cycle.");
    }
    const size_t count = static_cast<size_t>(frames) * 2;
    ensure_capacity(scope.result, count);
    const auto stream = scope.stream.handle;
    try {
        const double* input = nullptr;
        if (samples) {
            ensure_capacity(scope.input, frames);
            input = scope.input->data;
            check(cudaMemcpyAsync(scope.input->data, samples, frames * sizeof(double), cudaMemcpyHostToDevice, stream));
        }
        scope_kernel<<<1, 128, 0, stream>>>(scope.result->data, input, frames, shape,
            scope_phase::wrap_ticks(increment), amplitude, offset, scope_phase::round_ticks(duty), alpha,
            scope_phase::wrap_ticks(phase), state);
        check(cudaGetLastError());
        check(cudaMemcpyAsync(output, scope.result->data, count * sizeof(double), cudaMemcpyDeviceToHost, stream));
        check(cudaStreamSynchronize(stream));
    } catch (...) {
        cudaStreamSynchronize(stream);
        throw;
    }
}
}

extern "C" __declspec(dllexport) const char* dsp_cuda_error() { return error_message; }

extern "C" __declspec(dllexport) int dsp_cuda_device(char* name, int capacity) {
    return attempt([&] {
        cudaDeviceProp device;
        check(cudaGetDeviceProperties(&device, 0));
        std::snprintf(name, capacity, "%s", device.name);
    });
}

extern "C" __declspec(dllexport) int dsp_cuda_fir(const double* x, const double* h, double* y,
                                                size_t frames, int channels, int taps,
                                                int repeats, double* milliseconds) {
    return attempt([&] {
        check(cudaSetDevice(0));
        Fir fir;
        run_fir(fir, x, h, y, frames, channels, taps, repeats, milliseconds);
    });
}

extern "C" __declspec(dllexport) void* dsp_cuda_fir_create() {
    Fir* fir = nullptr;
    attempt([&] {
        check(cudaSetDevice(0));
        fir = new Fir();
    });
    return fir;
}

extern "C" __declspec(dllexport) void dsp_cuda_fir_close(void* instance) {
    delete static_cast<Fir*>(instance);
}

extern "C" __declspec(dllexport) int dsp_cuda_fir_process(void* instance, const double* x, const double* h,
                                                        double* y, size_t frames, int channels, int taps) {
    return attempt([&] {
        if (!instance) throw std::invalid_argument("FIR session is closed.");
        check(cudaSetDevice(0));
        run_fir(*static_cast<Fir*>(instance), x, h, y, frames, channels, taps, 0, nullptr);
    });
}

extern "C" __declspec(dllexport) void* dsp_cuda_scope_create() {
    Scope* scope = nullptr;
    attempt([&] {
        check(cudaSetDevice(0));
        scope = new Scope();
    });
    return scope;
}

extern "C" __declspec(dllexport) void dsp_cuda_scope_close(void* scope) {
    delete static_cast<Scope*>(scope);
}

extern "C" __declspec(dllexport) int dsp_cuda_scope(void* instance, double* output, int frames, int shape,
                                                  double increment, double amplitude, double offset, double duty,
                                                  double alpha, double phase, double state) {
    return attempt([&] {
        if (!instance) throw std::invalid_argument("Scope session is closed.");
        run_scope(*static_cast<Scope*>(instance), output, nullptr, frames, shape,
                  increment, amplitude, offset, duty, alpha, phase, state);
    });
}

extern "C" __declspec(dllexport) int dsp_cuda_scope_filter(void* instance, double* output, const double* samples,
                                                         int frames, double alpha, double state) {
    return attempt([&] {
        if (!instance || !samples) throw std::invalid_argument("Invalid formula samples or scope session.");
        run_scope(*static_cast<Scope*>(instance), output, samples, frames, 0, 0, 0, 0, 0, alpha, 0, state);
    });
}
