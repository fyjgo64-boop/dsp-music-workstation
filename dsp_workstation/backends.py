from dataclasses import dataclass, replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from shutil import which
import subprocess
from time import perf_counter

import numpy as np
from scipy import io, signal

from .dsp import channels, lowpass, tones


@dataclass(frozen=True)
class Case:
    x: np.ndarray
    h: np.ndarray
    fs: int

    def __post_init__(self):
        if np.iscomplexobj(self.x) or np.iscomplexobj(self.h):
            raise ValueError('FIR 输入与系数必须是实数')
        coefficients = np.asarray(self.h, dtype=np.float64)
        if coefficients.ndim == 2 and 1 in coefficients.shape:
            coefficients = coefficients.ravel()
        if coefficients.ndim != 1 or not coefficients.size or not np.isfinite(coefficients).all():
            raise ValueError('FIR 系数必须是非空、有限的向量')
        if not isinstance(self.fs, (int, np.integer)) or self.fs <= 0:
            raise ValueError('采样率必须是正整数')
        object.__setattr__(self, 'x', channels(self.x))
        object.__setattr__(self, 'h', np.ascontiguousarray(coefficients))

    @property
    def reference(self):
        return signal.lfilter(self.h, [1.0], self.x, axis=0)

    @property
    def identifier(self):
        digest = sha256()
        digest.update(f'fir-v1:{self.fs}:{self.x.shape}:{self.h.size}'.encode('ascii'))
        digest.update(self.x.astype('<f8', copy=False).tobytes())
        digest.update(self.h.astype('<f8', copy=False).tobytes())
        return digest.hexdigest()


def benchmark_case(seconds=10, order=1024):
    fs = 48000
    count = int(seconds * fs)
    _, left = tones((100, 1000, 8000), fs, count)
    _, right = tones((130, 1650, 6700), fs, count)
    return Case(np.column_stack((left, right)), lowpass(fs, 2500, order, 'hamming'), fs)


@dataclass(frozen=True)
class BackendResult:
    y: np.ndarray
    compute_ms: tuple[float, ...]
    elapsed_ms: float | None
    device: str
    algorithm: str

    @property
    def median_ms(self):
        return float(np.median(self.compute_ms))


def native_status():
    try:
        from . import _fir_native
        return _fir_native.__doc__ is not None
    except (ImportError, OSError):
        return False


def cpu_benchmark(case, key, repeats):
    if key == 'cpp':
        try:
            from . import _fir_native
        except (ImportError, OSError) as error:
            raise RuntimeError('C++ 扩展尚未加载，请运行 scripts/build_native.ps1') from error

        def filter_once():
            return _fir_native.fir(case.x, case.h)

        device, algorithm = '本机 CPU / C++', '直接 FIR'
    else:
        def filter_once():
            return signal.lfilter(case.h, [1.0], case.x, axis=0)

        device, algorithm = '本机 CPU / SciPy', 'lfilter FIR'

    filter_once()
    measurements = []
    for _ in range(repeats):
        started = perf_counter()
        y = filter_once()
        measurements.append((perf_counter() - started) * 1000)
    return BackendResult(y, tuple(measurements), None, device, algorithm)


def cuda_benchmark(case, repeats):
    try:
        import cupy as cp
    except (ImportError, OSError) as error:
        raise RuntimeError('CUDA 探索项需要可用的 CuPy 和 CUDA 运行库') from error

    # Use one CUDA thread per output sample and channel. The kernel has no header
    # dependencies, so NVRTC can compile it from a Unicode project directory.
    kernel = cp.RawKernel(r'''
    extern "C" __global__
    void fir(const double* x, const double* h, double* y,
             long long frames, int channels, int taps) {
        const long long index = (long long)blockIdx.x * blockDim.x + threadIdx.x;
        if (index >= frames * channels) return;
        const long long frame = index / channels;
        const int active = frame + 1 < taps ? (int)(frame + 1) : taps;
        double result = 0.0;
        for (int tap = 0; tap < active; ++tap) {
            result += h[tap] * x[index - (long long)tap * channels];
        }
        y[index] = result;
    }
    ''', 'fir')

    gpu = cp.cuda.Device()
    gpu.use()
    name = cp.cuda.runtime.getDeviceProperties(gpu.id)['name']
    if isinstance(name, bytes):
        name = name.decode(errors='replace')

    x = cp.asarray(case.x)
    h = cp.asarray(case.h)
    y = cp.empty_like(x)
    threads = 256
    grid = ((x.size + threads - 1) // threads,)
    arguments = (x, h, y, np.int64(x.shape[0]), np.int32(x.shape[1]), np.int32(h.size))
    kernel(grid, (threads,), arguments)
    gpu.synchronize()
    measures = []
    start = cp.cuda.Event()
    end = cp.cuda.Event()
    for _ in range(repeats):
        start.record()
        kernel(grid, (threads,), arguments)
        end.record()
        end.synchronize()
        measures.append(float(cp.cuda.get_elapsed_time(start, end)))
    return BackendResult(cp.asnumpy(y), tuple(measures), None, str(name), '并行直接 FIR')


def matlab_request(case, repeats=5):
    buffer = BytesIO()
    io.savemat(buffer, dict(protocol_version=np.int32(1), case_id=case.identifier,
                            x=case.x, h=case.h[:, None], fs=np.int32(case.fs),
                            repeats=np.int32(repeats)), format='5', do_compression=True)
    return buffer.getvalue()


def _mat_string(variables, name, default=''):
    value = variables.get(name)
    return str(np.asarray(value).ravel()[0]) if value is not None and np.size(value) else default


def matlab_result(data, case, elapsed=None, expected_repeats=None):
    try:
        response = io.loadmat(BytesIO(data))
    except Exception as error:
        raise ValueError('MATLAB 返回流不是可读取的 MAT 文件') from error
    version = np.asarray(response.get('protocol_version', 0))
    if version.size != 1 or version.item() != 1:
        raise ValueError('MATLAB 返回的协议版本应为 1')
    if _mat_string(response, 'case_id') != case.identifier:
        raise ValueError('结果与当前测试输入不匹配，请核对请求文件或实验参数')
    status = _mat_string(response, 'status', 'ok')
    if status.lower() != 'ok':
        raise ValueError(_mat_string(response, 'error_message', 'MATLAB 报告任务失败'))
    y = np.asarray(response.get('y'))
    if np.iscomplexobj(y) or not np.issubdtype(y.dtype, np.number):
        raise ValueError('MATLAB 输出 y 必须是实数矩阵')
    y = y.astype(np.float64, copy=False)
    if y.shape != case.x.shape or not np.isfinite(y).all():
        raise ValueError('MATLAB 结果必须是同长度、同声道数的有限数值矩阵')
    measurements = np.asarray(response.get('compute_ms'), dtype=np.float64).ravel()
    if not len(measurements) or not np.isfinite(measurements).all() or (measurements < 0).any():
        raise ValueError('MATLAB 结果缺少有效的 compute_ms 毫秒计时')
    if expected_repeats is not None and len(measurements) != expected_repeats:
        raise ValueError(f'MATLAB 应返回 {expected_repeats} 个 compute_ms 计时')
    return BackendResult(y, tuple(measurements), elapsed,
                         _mat_string(response, 'device', '远端 MATLAB'), 'filter FIR')


def run_matlab(case, repeats, host='', command='', *, endpoint=None):
    if endpoint is not None:
        started = perf_counter()
        response = endpoint.run(matlab_request(case, repeats))
        return matlab_result(response, case, (perf_counter() - started) * 1000, repeats)
    host = host.strip()
    command = command.strip()
    if not host or not command:
        raise RuntimeError('请配置 MATLAB 的 SSH 入口和远端启动命令')
    if host.startswith('-') or not re.fullmatch(r'[A-Za-z0-9_@.\-:\[\]]+', host):
        raise ValueError('请输入 SSH 别名，或用户名@地址')
    ssh = which('ssh')
    if not ssh:
        raise RuntimeError('找不到 OpenSSH 客户端 ssh')
    payload = matlab_request(case, repeats)
    started = perf_counter()
    try:
        run = subprocess.run([ssh, '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', host, command],
                             input=payload, capture_output=True, timeout=120, check=False,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired as error:
        raise RuntimeError('等待远端 MATLAB 结果超时') from error
    if run.returncode:
        details = run.stderr.decode(errors='replace').strip()[-1500:]
        raise RuntimeError(f'MATLAB 任务退出码 {run.returncode}。{details}')
    return matlab_result(run.stdout, case, (perf_counter() - started) * 1000)


def run_benchmark(case, backend, repeats=5, host='', command='', *, endpoint=None):
    if not isinstance(repeats, (int, np.integer)) or not 1 <= repeats <= 100:
        raise ValueError('重复次数应为 1 至 100 的整数')
    started = perf_counter()
    if backend == 'matlab':
        return run_matlab(case, repeats, host, command, endpoint=endpoint)
    if backend == 'cuda':
        result = cuda_benchmark(case, repeats)
    elif backend in ('scipy', 'cpp'):
        result = cpu_benchmark(case, backend, repeats)
    else:
        raise ValueError('未知计算后端')
    return replace(result, elapsed_ms=(perf_counter() - started) * 1000)


def load_matlab_file(path, case):
    return matlab_result(Path(path).read_bytes(), case)
