#include <cuda_runtime.h>

#include <cstdio>
#include <memory>
#include <stdexcept>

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

__global__ void scope_kernel(double* output, const double* input, int count, int shape, double increment,
                             double amplitude, double offset, double duty, double alpha,
                             double phase, double state) {
    const int lane = threadIdx.x;
    const int span = (count + blockDim.x - 1) / blockDim.x;
    const int first = lane * span;
    const int last = min(count, first + span);
    const double decay = 1 - alpha;
    __shared__ double gain[128], bias[128];
    double a = 1, b = 0;
    for (int i = first; i < last; ++i) {
        double x;
        if (input) {
            x = input[i];
        } else {
            double position = phase + i * increment;
            position -= floor(position);
            double wave;
            switch (shape) {
                case 1: wave = position < duty ? 1.0 : -1.0; break;
                case 2: wave = 1.0 - 4.0 * fabs(position - 0.5); break;
                case 3: wave = 2.0 * position - 1.0; break;
                default: wave = sin(position * 6.283185307179586); break;
            }
            x = fmax(-1.0, fmin(1.0, wave * amplitude + offset));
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
    if (frames < 1 || frames > 4096) throw std::invalid_argument("Scope block size must be 1 to 4096.");
    const size_t count = static_cast<size_t>(frames) * 2;
    if (!scope.result || scope.result->length < count) scope.result = std::make_unique<DeviceBuffer>(count);
    const double* input = nullptr;
    if (samples) {
        if (!scope.input || scope.input->length < static_cast<size_t>(frames)) {
            scope.input = std::make_unique<DeviceBuffer>(frames);
        }
        input = scope.input->data;
        check(cudaMemcpyAsync(scope.input->data, samples, frames * sizeof(double),
                              cudaMemcpyHostToDevice, scope.stream.handle));
    }
    scope_kernel<<<1, 128, 0, scope.stream.handle>>>(scope.result->data, input, frames, shape,
        increment, amplitude, offset, duty, alpha, phase, state);
    check(cudaGetLastError());
    check(cudaMemcpyAsync(output, scope.result->data, count * sizeof(double),
                          cudaMemcpyDeviceToHost, scope.stream.handle));
    check(cudaStreamSynchronize(scope.stream.handle));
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
        const size_t count = frames * channels;
        const size_t bytes = count * sizeof(double);
        Stream stream(false);
        DeviceBuffer input(count), coefficients(taps), output(count);
        check(cudaMemcpyAsync(input.data, x, bytes, cudaMemcpyHostToDevice, stream.handle));
        check(cudaMemcpyAsync(coefficients.data, h, taps * sizeof(double), cudaMemcpyHostToDevice, stream.handle));
        constexpr int threads = 256;
        const unsigned blocks = static_cast<unsigned>((count + threads - 1) / threads);
        fir_kernel<<<blocks, threads, 0, stream.handle>>>(input.data, coefficients.data, output.data, frames, channels, taps);
        check(cudaGetLastError());
        check(cudaStreamSynchronize(stream.handle));
        Event start, end;
        for (int i = 0; i < repeats; ++i) {
            check(cudaEventRecord(start.handle, stream.handle));
            fir_kernel<<<blocks, threads, 0, stream.handle>>>(input.data, coefficients.data, output.data, frames, channels, taps);
            check(cudaGetLastError());
            check(cudaEventRecord(end.handle, stream.handle));
            check(cudaEventSynchronize(end.handle));
            float time = 0;
            check(cudaEventElapsedTime(&time, start.handle, end.handle));
            milliseconds[i] = time;
        }
        check(cudaMemcpyAsync(y, output.data, bytes, cudaMemcpyDeviceToHost, stream.handle));
        check(cudaStreamSynchronize(stream.handle));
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
        run_scope(*static_cast<Scope*>(instance), output, nullptr, frames, shape,
                  increment, amplitude, offset, duty, alpha, phase, state);
    });
}

extern "C" __declspec(dllexport) int dsp_cuda_scope_filter(void* instance, double* output, const double* samples,
                                                         int frames, double alpha, double state) {
    return attempt([&] {
        run_scope(*static_cast<Scope*>(instance), output, samples, frames, 0, 0, 0, 0, 0, alpha, 0, state);
    });
}
