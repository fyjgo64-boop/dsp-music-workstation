from dataclasses import dataclass
from math import cos, pi, sin
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import signal

from .audio import AudioPlayer, MonitorBuffer
from .dsp import AudioProgram
from .studio_model import identifier


CENTERS = (80, 250, 800, 2500, 6000, 12000)
EQ_RATE = 48000
EQ_ORDER = 1024
FIR_DENOMINATOR = np.ones(1, dtype=np.float32)


@dataclass(frozen=True)
class EqPlan:
    rate: int
    mode: str
    coefficients: np.ndarray

    @property
    def delay(self):
        return EQ_ORDER // 2 if self.mode == 'fir' else 0

    def response(self, frequencies):
        if self.mode == 'fir':
            return signal.freqz(self.coefficients, worN=frequencies, fs=self.rate)[1]
        return signal.sosfreqz(self.coefficients, worN=frequencies, fs=self.rate)[1]


def equalizer_plan(rate, gains, mode, window='hamming'):
    if mode == 'fir':
        # Interpolate the six gain points in log frequency. A symmetric
        # 1025-tap FIR produces the same fixed delay for every band.
        nyquist = rate / 2
        frequencies = np.unique([0, nyquist, *np.geomspace(1, nyquist, 257), *CENTERS])
        targets = np.interp(np.log(np.maximum(frequencies, 1)), np.log(CENTERS), gains)
        coeffs = signal.firwin2(EQ_ORDER + 1, frequencies, 10 ** (targets / 20), fs=rate, window=window)
    else:
        sections = []
        for frequency, gain in zip(CENTERS, gains):
            amplitude = 10 ** (gain / 40)
            angle = 2 * pi * frequency / rate
            alpha = sin(angle) / 2
            common = -2 * cos(angle)
            sections.append((1 + alpha * amplitude, common, 1 - alpha * amplitude,
                             1 + alpha / amplitude, common, 1 - alpha / amplitude))
        coeffs = np.array(sections)
        coeffs /= coeffs[:, 3, None]
    return EqPlan(rate, mode, coeffs.astype(np.float32))


class EqState:
    def __init__(self, plan, samples, frame=0):
        self.plan, self.samples = plan, samples
        if plan.mode == 'fir':
            self.history = np.zeros((len(plan.coefficients) - 1, 2), dtype=np.float32)
        else:
            self.history = np.zeros((len(plan.coefficients), 2, 2), dtype=np.float32)
        start = max(0, frame + plan.delay - 4096)
        end = frame + plan.delay
        if end > start:
            self._filter(self._data(start, end - start))

    def _data(self, start, count):
        data = self.samples[start:start + count]
        if len(data) < count:
            data = np.pad(data, ((0, count - len(data)), (0, 0)))
        return data

    def _filter(self, data):
        if self.plan.mode == 'fir':
            result, self.history = signal.lfilter(self.plan.coefficients, FIR_DENOMINATOR,
                                                   data, axis=0, zi=self.history)
        else:
            result, self.history = signal.sosfilt(self.plan.coefficients, data, axis=0, zi=self.history)
        return result

    def process(self, frame, count):
        return self._filter(self._data(frame + self.plan.delay, count))


class EqualizerPlayer(AudioPlayer):
    def __init__(self, samples, plan):
        super().__init__(AudioProgram(plan.rate, (), 0, samples, ()))
        self.plan = plan
        self.monitor = MonitorBuffer(4096, 4)
        self.processor = self.previous = None
        self.next_frame = None
        self.fade = 0
        self.gain = 1.0
        self.wet = 1.0
        self.listen = (False, 1.0)

    def start(self):
        if self.position >= len(self.program.dry):
            self.seek(0)
        super().start()

    def rewind(self):
        self.pause()
        self.seek(0)

    def seek(self, frame):
        was_active = self.active
        self.pause()
        self.position = min(len(self.program.dry), max(0, frame))
        self.monitor = MonitorBuffer(4096, 4)
        self.next_frame = None
        if was_active:
            self.start()

    def render(self, outdata):
        outdata.fill(0)
        pos = self.position
        count = min(len(outdata), len(self.program.dry) - pos)
        if not count:
            return
        samples = self.program.dry
        plan = self.plan
        if self.next_frame != pos or self.processor is None:
            self.processor = EqState(plan, samples, pos)
            self.previous = None
        elif self.processor.plan is not plan and self.previous is None:
            self.previous = self.processor
            self.processor = EqState(plan, samples, pos)
            self.fade = 0
        wet = self.processor.process(pos, count)
        if self.previous is not None:
            previous = self.previous.process(pos, count)
            length = max(1, round(plan.rate * .035))
            weight = np.minimum(1.0, np.arange(self.fade, self.fade + count, dtype=np.float32) / length)
            wet = previous * (1 - weight[:, None]) + wet * weight[:, None]
            self.fade += count
            if self.fade >= length:
                self.previous = None
        dry = samples[pos:pos + count]
        bypass, volume = self.listen
        target = 0.0 if bypass else 1.0
        step = np.arange(1, count + 1, dtype=np.float32)
        change = np.exp(-step / (.015 * plan.rate))
        level = volume + (self.gain - volume) * change
        mix = target + (self.wet - target) * change
        outdata[:count] = (dry + (wet - dry) * mix[:, None]) * level[:, None]
        self.gain, self.wet = float(level[-1]), float(mix[-1])
        if np.abs(outdata[:count]).max() > 1:
            self.clipped_blocks += 1
            np.clip(outdata, -1, 1, out=outdata)
        self.position += count
        self.next_frame = self.position
        self.monitor.write(np.column_stack((dry, wet)))


def export_equalizer(path, samples, plan):
    path = Path(path)
    staged = path.with_name(f'.{path.stem}.{identifier()}.wav')
    state = EqState(plan, samples)
    try:
        with sf.SoundFile(staged, 'w', plan.rate, 2, subtype='PCM_24', format='WAV') as output:
            for position in range(0, len(samples), 16384):
                output.write(state.process(position, min(16384, len(samples) - position)))
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)
