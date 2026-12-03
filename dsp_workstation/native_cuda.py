from ctypes import CDLL, c_char_p, c_double, c_int, c_size_t, c_void_p, create_string_buffer
from functools import lru_cache
from pathlib import Path

import numpy as np


@lru_cache(maxsize=1)
def library():
    path = Path(__file__).with_name('dsp_cuda.dll')
    try:
        dll = CDLL(str(path))
    except OSError as error:
        raise RuntimeError('请运行 scripts/build_cuda.ps1 并确认 NVIDIA 驱动可用') from error
    dll.dsp_cuda_error.argtypes = []
    dll.dsp_cuda_error.restype = c_char_p
    dll.dsp_cuda_device.argtypes = [c_void_p, c_int]
    dll.dsp_cuda_device.restype = c_int
    dll.dsp_cuda_fir.argtypes = [c_void_p, c_void_p, c_void_p, c_size_t, c_int, c_int, c_int, c_void_p]
    dll.dsp_cuda_fir.restype = c_int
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


def fir(samples, coefficients, repeats):
    dll = library()
    output = np.empty_like(samples)
    milliseconds = np.empty(repeats)
    frames, channels = samples.shape
    _checked(dll, dll.dsp_cuda_fir(samples.ctypes.data, coefficients.ctypes.data, output.ctypes.data,
                                  frames, channels, len(coefficients), repeats, milliseconds.ctypes.data))
    return output, tuple(milliseconds)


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
