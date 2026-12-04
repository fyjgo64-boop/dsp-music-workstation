from ctypes import CDLL, c_char_p, c_double, c_int, c_size_t, c_void_p, create_string_buffer
from functools import lru_cache
from operator import index
from pathlib import Path
from threading import Lock

import numpy as np


MAX_C_INT = np.iinfo(np.intc).max


@lru_cache(maxsize=1)
def library():
    path = Path(__file__).with_name('dsp_cuda.dll')
    try:
        dll = CDLL(str(path))
        create_fir = dll.dsp_cuda_fir_create
    except (OSError, AttributeError) as error:
        raise RuntimeError('请重新构建原生 CUDA 库并确认 NVIDIA 驱动可用') from error
    dll.dsp_cuda_error.argtypes = []
    dll.dsp_cuda_error.restype = c_char_p
    dll.dsp_cuda_device.argtypes = [c_void_p, c_int]
    dll.dsp_cuda_device.restype = c_int
    dll.dsp_cuda_fir.argtypes = [c_void_p, c_void_p, c_void_p, c_size_t, c_int, c_int, c_int, c_void_p]
    dll.dsp_cuda_fir.restype = c_int
    create_fir.argtypes = []
    create_fir.restype = c_void_p
    dll.dsp_cuda_fir_close.argtypes = [c_void_p]
    dll.dsp_cuda_fir_close.restype = None
    dll.dsp_cuda_fir_process.argtypes = [c_void_p, c_void_p, c_void_p, c_void_p, c_size_t, c_int, c_int]
    dll.dsp_cuda_fir_process.restype = c_int
    dll.dsp_cuda_scope_create.argtypes = []
    dll.dsp_cuda_scope_create.restype = c_void_p
    dll.dsp_cuda_scope_close.argtypes = [c_void_p]
    dll.dsp_cuda_scope_close.restype = None
    dll.dsp_cuda_scope.argtypes = [c_void_p, c_void_p, c_int, c_int, *([c_double] * 7)]
    dll.dsp_cuda_scope.restype = c_int
    if hasattr(dll, 'dsp_cuda_scope_filter'):
        dll.dsp_cuda_scope_filter.argtypes = [c_void_p, c_void_p, c_void_p, c_int, c_double, c_double]
        dll.dsp_cuda_scope_filter.restype = c_int
    return dll


def _checked(dll, result):
    if result:
        raise RuntimeError('原生 CUDA 运行失败。' + dll.dsp_cuda_error().decode('utf-8', errors='replace'))


def device_name():
    dll = library()
    name = create_string_buffer(256)
    _checked(dll, dll.dsp_cuda_device(name, len(name)))
    return name.value.decode('utf-8', errors='replace')


def _fir_inputs(samples, coefficients):
    samples, coefficients = np.asarray(samples), np.asarray(coefficients)
    if samples.ndim != 2 or not samples.size or samples.shape[1] > MAX_C_INT:
        raise ValueError('CUDA FIR 样本必须是非空的样本 × 声道矩阵')
    if coefficients.ndim != 1 or not 1 <= coefficients.size <= MAX_C_INT:
        raise ValueError('CUDA FIR 系数必须是非空向量')
    if np.iscomplexobj(samples) or np.iscomplexobj(coefficients):
        raise ValueError('CUDA FIR 样本和系数必须是实数')
    samples = np.require(samples, dtype=np.float64, requirements=('C', 'A'))
    coefficients = np.require(coefficients, dtype=np.float64, requirements=('C', 'A'))
    if not np.isfinite(samples).all() or not np.isfinite(coefficients).all():
        raise ValueError('CUDA FIR 样本和系数必须是有限值')
    return samples, coefficients


def fir(samples, coefficients, repeats):
    repeats = index(repeats)
    if not 1 <= repeats <= MAX_C_INT:
        raise ValueError('CUDA FIR 测量次数必须是正整数')
    samples, coefficients = _fir_inputs(samples, coefficients)
    dll = library()
    output = np.empty_like(samples)
    milliseconds = np.empty(repeats)
    frames, channels = samples.shape
    _checked(dll, dll.dsp_cuda_fir(samples.ctypes.data, coefficients.ctypes.data, output.ctypes.data,
                                  frames, channels, len(coefficients), repeats, milliseconds.ctypes.data))
    return output, tuple(milliseconds)


class CudaFir:
    """Reusable device buffers for normal FIR processing."""
    def __init__(self):
        self.dll = library()
        self.lock = Lock()
        self.handle = self.dll.dsp_cuda_fir_create()
        _checked(self.dll, self.handle is None)

    def process(self, samples, coefficients):
        samples, coefficients = _fir_inputs(samples, coefficients)
        frames, channels = samples.shape
        output = np.empty_like(samples)
        with self.lock:
            if self.handle is None:
                raise RuntimeError('CUDA FIR 会话已关闭')
            _checked(self.dll, self.dll.dsp_cuda_fir_process(
                self.handle, samples.ctypes.data, coefficients.ctypes.data, output.ctypes.data,
                frames, channels, len(coefficients)))
        return output

    def close(self):
        with self.lock:
            if self.handle is not None:
                self.dll.dsp_cuda_fir_close(self.handle)
                self.handle = None


class CudaScope:
    def __init__(self):
        self.dll = library()
        self.handle = None

    def __enter__(self):
        self.handle = self.dll.dsp_cuda_scope_create()
        _checked(self.dll, self.handle is None)
        return self

    def __exit__(self, *_):
        self.dll.dsp_cuda_scope_close(self.handle)
        self.handle = None

    def compute(self, count, waveform, *parameters):
        if self.handle is None:
            raise RuntimeError('CUDA 实时会话尚未打开')
        if not 1 <= count <= 4096:
            raise ValueError('实时 CUDA 数据块应为 1 至 4096 样点')
        output = np.empty((count, 2))
        _checked(self.dll, self.dll.dsp_cuda_scope(self.handle, output.ctypes.data, count, waveform, *parameters))
        return output

    def filter(self, samples, alpha, state):
        if self.handle is None:
            raise RuntimeError('CUDA 实时会话尚未打开')
        process = getattr(self.dll, 'dsp_cuda_scope_filter', None)
        if process is None:
            raise RuntimeError('当前 CUDA 库需重新构建才能使用公式波形')
        samples = np.ascontiguousarray(samples, dtype=np.float64)
        if samples.ndim != 1 or not 1 <= len(samples) <= 4096:
            raise ValueError('实时 CUDA 数据块应为 1 至 4096 样点')
        output = np.empty((len(samples), 2))
        _checked(self.dll, process(self.handle, output.ctypes.data, samples.ctypes.data,
                                   len(samples), alpha, state))
        return output
