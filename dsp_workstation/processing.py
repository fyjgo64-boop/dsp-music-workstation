from threading import Event, Lock, Thread
from time import perf_counter

import numpy as np
from scipy.signal import lfilter


BACKEND_LABELS = (
    ('cpp', 'C++ · CPU'),
    ('cuda', 'CUDA · GPU'),
    ('matlab-local', 'MATLAB · 本机'),
    ('fpga', 'ACG720 · FPGA'),
)


def scipy_fir(samples, coefficients):
    return lfilter(coefficients, [1.0], samples, axis=0)


class ProcessingRoute:
    """A selected compute target, shared by the instrument and audio pages."""

    def __init__(self, kind, *, matlab=None, fpga_port=None):
        self.kind = kind
        self.matlab = matlab
        self.fpga_port = fpga_port
        self.stop = Event()
        self._lock = Lock()
        self._cuda = None
        self._matlab = None
        self._fpga = None
        self._gain = None

    def fir(self, samples, coefficients):
        if np.iscomplexobj(samples) or np.iscomplexobj(coefficients):
            raise ValueError('FIR 样本和系数必须是实数')
        samples = np.asarray(samples, dtype=np.float64, order='C')
        if samples.ndim == 1:
            return self._fir(samples[:, None], coefficients)[:, 0]
        return self._fir(samples, coefficients)

    def _fir(self, samples, coefficients):
        if self.stop.is_set():
            raise RuntimeError('计算后端已关闭')
        h = np.ascontiguousarray(coefficients, dtype=np.float64)
        if self.kind == 'cpp':
            from . import _fir_native
            return _fir_native.fir(samples, h)
        if self.kind == 'cuda':
            from .native_cuda import CudaFir
            with self._lock:
                if self.stop.is_set():
                    raise RuntimeError('计算后端已关闭')
                if self._cuda is None:
                    self._cuda = CudaFir()
                engine = self._cuda
            return engine.process(samples, h)
        if self.kind == 'matlab-local':
            return self._matlab_fir(samples, h)
        if self.kind == 'fpga':
            from .fpga_dsp import FpgaDsp
            with self._lock:
                if self._fpga is None:
                    self._fpga = FpgaDsp(self.fpga_port, self.stop)
                engine = self._fpga
            return engine.fir(samples, h)
        raise ValueError('未知计算后端')

    def master(self, samples, gain):
        if self.kind != 'fpga':
            return self.fir(samples, (gain,))
        # Keep PCM on the audio clock. The USB link carries control changes
        # for the master stage and full DSP blocks for offline processing.
        cached = self._gain
        if cached is None or cached[0] != gain:
            coefficient = float(self.fir(np.ones(1), (gain,))[0])
            cached = self._gain = (gain, coefficient)
        return samples * cached[1]

    def _matlab_fir(self, samples, h):
        from .scope_ssh import MATLAB_FIR_BLOCK, validate_matlab_fir_shape

        validate_matlab_fir_shape(samples, h)
        overlap = len(h) - 1
        step = MATLAB_FIR_BLOCK - overlap
        result = np.empty_like(samples)
        for start in range(0, len(samples), step):
            end = min(start + step, len(samples))
            history = min(start, overlap)
            with self._lock:
                if self.stop.is_set():
                    raise RuntimeError('计算后端已关闭')
                if self._matlab is None:
                    from .matlab_local import LocalMatlabStream
                    self._matlab = LocalMatlabStream(self.matlab, self.stop).__enter__()
                result[start:end] = self._matlab.fir(samples[start-history:end], h)[history:]
        return result

    def benchmark(self, case, repeats):
        from .backends import BackendResult, run_benchmark
        if self.kind in ('cpp', 'cuda'):
            return run_benchmark(case, self.kind, repeats)
        if self.kind == 'matlab-local':
            if self.matlab is None:
                raise RuntimeError('请先选择这台电脑安装的 matlab.exe')
            return run_benchmark(case, 'matlab', repeats, endpoint=self.matlab)
        started = perf_counter()
        measured = []
        for _ in range(repeats):
            begin = perf_counter()
            result = self.fir(case.x, case.h)
            measured.append((perf_counter() - begin) * 1000)
        return BackendResult(result, tuple(measured), (perf_counter() - started) * 1000,
                             'ACG720', '板载定点 FIR · 含 J2 串口往返')

    def close(self, *, wait=False):
        self.stop.set()

        def finish():
            with self._lock:
                if self._cuda is not None:
                    self._cuda.close()
                    self._cuda = None
                if self._matlab is not None:
                    self._matlab.__exit__(None, None, None)
                    self._matlab = None
                if self._fpga is not None:
                    self._fpga.close()

        if wait:
            finish()
        elif self.kind in ('cuda', 'matlab-local', 'fpga'):
            Thread(target=finish, name=f'Close {self.kind}', daemon=False).start()
