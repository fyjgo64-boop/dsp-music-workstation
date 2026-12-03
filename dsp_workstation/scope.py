from dataclasses import dataclass
from math import expm1, pi
from threading import Event, Thread
from time import perf_counter

import numpy as np
from scipy.signal import lfilter

from .scope_trigger import Sweep, Trigger, TriggerDetector


RATE = 50_000
BLOCK = 1024
COLUMNS = 512
STRIDES = (1, 2, 4, 8, 16, 32, 64)
WAVES = ('正弦', '方波', '三角', '锯齿')


@dataclass(frozen=True)
class ScopeSettings:
    waveform: int = 0
    frequency: float = 440
    amplitude: float = 0.8
    offset: float = 0
    duty: float = 0.5
    cutoff: float = 1800
    enabled: bool = True
    running: bool = True
    stride: int = 2
    trigger: Trigger = Trigger()

    def __post_init__(self):
        if (self.waveform not in range(4) or not 1 <= self.frequency <= 10_000 or
                not 0 <= self.amplitude <= 1 or not -1 <= self.offset <= 1 or
                not 0.01 <= self.duty <= 0.99 or not 1 <= self.cutoff <= 24_999 or
                self.stride not in STRIDES or not isinstance(self.trigger, Trigger)):
            raise ValueError('波形发生器或示波器参数超出范围')

    @property
    def alpha(self):
        return -expm1(-2 * pi * self.cutoff / RATE)


@dataclass(frozen=True)
class ScopeFrame:
    samples: np.ndarray
    sample_rate: float
    serial: int
    compute_ms: float
    missed: int = 0
    aligned: bool = False
    hdmi: bool | None = None
    trigger_index: float | None = None
    single_done: bool = False


def reference_block(count, waveform, increment, amplitude, offset, duty, alpha, phase, state):
    cycle = (phase + np.arange(count) * increment) % 1
    if waveform == 0:
        raw = np.sin(2 * np.pi * cycle)
    elif waveform == 1:
        raw = np.where(cycle < duty, 1.0, -1.0)
    elif waveform == 2:
        raw = 1 - 4 * np.abs(cycle - 0.5)
    else:
        raw = 2 * cycle - 1
    raw = np.clip(raw * amplitude + offset, -1, 1)
    filtered, _ = lfilter([alpha], [1, alpha - 1], raw, zi=[(1 - alpha) * state])
    return np.column_stack((raw, filtered))


class Generator:
    def __init__(self, compute):
        self.compute = compute
        self.phase = 0.0
        self.state = 0.0

    def step(self, settings, count=BLOCK):
        increment = settings.frequency / RATE
        amplitude = settings.amplitude if settings.enabled else 0
        offset = settings.offset if settings.enabled else 0
        samples = self.compute(count, settings.waveform, increment, amplitude, offset,
                               settings.duty, settings.alpha, self.phase, self.state)
        self.phase = (self.phase + count * increment) % 1
        self.state = float(samples[-1, 1])
        return samples


class Capture:
    def __init__(self, columns=COLUMNS, max_stride=max(STRIDES)):
        capacity = 2 * columns * max_stride + BLOCK
        self.buffer = np.zeros((capacity * 2, 2))
        self.capacity = capacity
        self.columns = columns
        self.end = 0
        self.total = 0
        self.armed_at = 0
        self.config = None
        self.detector = None
        self.pending = None
        self.rearm = 0
        self.single_done = False

    def append(self, samples):
        # Mirror the ring so the latest full record is always a contiguous view.
        first = min(len(samples), self.capacity - self.end)
        self.buffer[self.end:self.end + first] = samples[:first]
        mirrored = self.end + self.capacity
        self.buffer[mirrored:mirrored + first] = samples[:first]
        remaining = len(samples) - first
        self.buffer[:remaining] = samples[first:]
        self.buffer[self.capacity:self.capacity + remaining] = samples[first:]
        self.end = (self.end + len(samples)) % self.capacity
        self.total += len(samples)

    def process(self, samples, settings):
        config = settings.trigger
        if self.config != settings:
            self.config = settings
            self.detector = TriggerDetector(config, RATE)
            self.armed_at = self.total
            self.pending = None
            self.rearm = self.total
            self.single_done = False

        start = self.total
        self.append(samples)
        if not settings.running or self.single_done:
            return None

        stride = settings.stride
        length = (self.columns - 1) * stride + 1
        if config.sweep == Sweep.FREE:
            if self.total - self.armed_at >= length:
                return self._record(self.total - length, stride), None
            return None

        pre_columns = config.pre_columns(self.columns)
        pre_samples = pre_columns * stride
        events = self.detector.events(samples[:, config.source], start)
        if self.pending is None:
            eligible = max(self.armed_at + pre_samples, self.rearm)
            match = np.searchsorted(events, eligible)
            if match < len(events):
                self.pending = int(events[match]) - pre_samples
            elif config.sweep == Sweep.AUTO and self.total >= max(eligible + RATE // 10, self.armed_at + length):
                self.rearm = self.total
                return self._record(self.total - length, stride), None
        if self.pending is None or self.pending + length > self.total:
            return None

        record = self._record(self.pending, stride)
        trigger_sample = self.pending + pre_samples
        self.rearm = max(self.pending + length, trigger_sample + round(config.holdoff_ms * RATE / 1000))
        self.pending = None
        self.single_done = config.sweep == Sweep.SINGLE
        return record, pre_columns

    def _record(self, start, stride):
        begin = self.end + self.capacity - (self.total - start)
        return self.buffer[begin:begin + self.columns * stride:stride].copy()


class ScopeStream:
    """Publish the latest complete trace from a worker with a sample clock."""

    def __init__(self, backend, settings, *, endpoint=None, port=None):
        self.settings = settings
        self.frame = None
        self.error = ''
        self.ready = False
        self.stop = Event()
        self.thread = Thread(target=self._run, args=(backend, endpoint, port),
                             name=f'Scope {backend}', daemon=True)
        self.thread.start()

    def _run(self, backend, endpoint, port):
        try:
            if backend == 'fpga':
                from .scope_uart import HardwareScope
                with HardwareScope(port) as device:
                    while not self.stop.is_set():
                        self.frame = device.read(self.settings, self.stop)
                        self.ready = True
                return
            if backend == 'matlab':
                from .scope_ssh import MatlabScope
                with MatlabScope(endpoint, self.stop) as device:
                    self._timed_blocks(Generator(device.compute))
                return
            if backend == 'cuda':
                from .native_cuda import CudaScope
                with CudaScope() as device:
                    self._timed_blocks(Generator(device.compute))
                return
            elif backend == 'cpp':
                from . import _fir_native
                compute = _fir_native.scope_block
            elif backend == 'simulator':
                compute = reference_block
            else:
                raise ValueError('无效的实时仪器后端')
            self._timed_blocks(Generator(compute))
        except Exception as error:
            if not self.stop.is_set():
                self.error = str(error) or type(error).__name__

    def _timed_blocks(self, generator):
        capture = Capture()
        interval = BLOCK / RATE
        deadline = perf_counter()
        missed = serial = 0
        while not self.stop.is_set():
            settings = self.settings
            started = perf_counter()
            samples = generator.step(settings)
            elapsed = perf_counter() - started
            self.ready = True
            recorded = capture.process(samples, settings)
            if recorded is not None:
                trace, position = recorded
                serial += 1
                self.frame = ScopeFrame(trace, RATE / settings.stride, serial, elapsed * 1000,
                                        missed, position is not None, trigger_index=position,
                                        single_done=capture.single_done)
            deadline += interval
            remaining = deadline - perf_counter()
            if remaining < -interval:
                missed += int(-remaining / interval)
                deadline = perf_counter()
            elif remaining > 0:
                self.stop.wait(remaining)
