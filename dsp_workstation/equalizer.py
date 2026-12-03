from collections import deque
from dataclasses import dataclass
from math import cos, pi, sin
from pathlib import Path
from threading import Event, Thread

import numpy as np
import soundfile as sf
from scipy import signal

from .audio import AudioPlayer, MonitorBuffer
from .dsp import AudioProgram
from .sound_io import audio_api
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
    def __init__(self, plan, samples, frame=0, processing=None, *, live=False):
        self.plan, self.samples = plan, samples
        self.processing = processing
        self.coefficients = plan.coefficients
        if live and processing is not None and processing.kind == 'fpga' and plan.mode == 'fir':
            self.coefficients = processing.fir(self.coefficients, (1.0,)).astype(np.float32)
            self.processing = None
        if self.processing is not None and plan.mode == 'fir':
            return
        if plan.mode == 'fir':
            self.history = np.zeros((len(plan.coefficients) - 1, 2), dtype=np.float32)
        else:
            self.history = np.zeros((len(plan.coefficients), 2, 2), dtype=np.float32)
        start = max(0, frame + plan.delay - 4096)
        end = frame + plan.delay
        if end > start:
            self._filter(self._data(start, end - start))

    def _data(self, start, count):
        lead = max(0, -start)
        data = self.samples[max(0, start):max(0, start + count)]
        if len(data) < count:
            data = np.pad(data, ((lead, count - lead - len(data)), (0, 0)))
        return data

    def _filter(self, data):
        if self.plan.mode == 'fir':
            result, self.history = signal.lfilter(self.coefficients, FIR_DENOMINATOR,
                                                   data, axis=0, zi=self.history)
        else:
            result, self.history = signal.sosfilt(self.plan.coefficients, data, axis=0, zi=self.history)
        return result

    def process(self, frame, count):
        if self.processing is not None and self.plan.mode == 'fir':
            h = self.plan.coefficients
            history = len(h) - 1
            data = self._data(frame + self.plan.delay - history, count + history)
            return self.processing.fir(data, h)[-count:].astype(np.float32)
        return self._filter(self._data(frame + self.plan.delay, count))


class EqualizerRender:
    def __init__(self, samples, processing):
        self.samples = samples
        self.processing = processing
        self.processor = self.previous = None
        self.next_frame = None
        self.fade = 0

    def block(self, plan, pos, count):
        if self.next_frame != pos or self.processor is None:
            self.processor = EqState(plan, self.samples, pos, self.processing, live=True)
            self.previous = None
        elif self.processor.plan is not plan and self.previous is None:
            self.previous = self.processor
            self.processor = EqState(plan, self.samples, pos, self.processing, live=True)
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
        self.next_frame = pos + count
        return wet


class EqualizerPlayer(AudioPlayer):
    def __init__(self, samples, plan):
        super().__init__(AudioProgram(plan.rate, (), 0, samples, ()))
        self.plan = plan
        self.monitor = MonitorBuffer(4096, 4)
        self.direct = EqualizerRender(samples, None)
        self.processing = None
        self.prepared = None
        self.render_stop = Event()
        self.render_worker = None
        self.error = ''
        self.gain = 1.0
        self.wet = 1.0
        self.listen = (False, 1.0)

    def start(self):
        if self.active:
            return
        if self.position >= len(self.program.dry):
            self.seek(0)
        self.error = ''
        if self.processing is not None:
            self.prepared = deque()
            self.render_stop = Event()
            self.render_worker = Thread(target=self._prepare, name='Equalizer render', daemon=True,
                                        args=(self.position, self.processing, self.prepared, self.render_stop))
            self.render_worker.start()
        try:
            super().start()
        except Exception:
            self._stop_worker()
            raise

    def pause(self):
        super().pause()
        self._stop_worker()

    def close(self):
        self.render_stop.set()
        super().close()
        self._stop_worker()

    def _stop_worker(self):
        self.render_stop.set()
        if self.render_worker is not None:
            self.render_worker.join(timeout=.65)
            self.render_worker = None
        self.prepared = None

    def rewind(self):
        self.pause()
        self.seek(0)

    def seek(self, frame):
        was_active = self.active
        self.pause()
        self.position = min(len(self.program.dry), max(0, frame))
        self.monitor = MonitorBuffer(4096, 4)
        self.direct.next_frame = None
        if was_active:
            self.start()

    def render(self, outdata):
        outdata.fill(0)
        pos = self.position
        count = min(len(outdata), len(self.program.dry) - pos)
        if not count:
            return
        wet = self.direct.block(self.plan, pos, count)
        dry = self.program.dry[pos:pos + count]
        self._listen_to(outdata, dry, wet)

    def _prepare(self, frame, processing, ready, stop):
        renderer = EqualizerRender(self.program.dry, processing)
        try:
            while frame < len(renderer.samples) and not stop.is_set():
                if len(ready) >= (6 if processing.kind == 'fpga' else 3):
                    stop.wait(.003)
                    continue
                count = min(self.blocksize, len(renderer.samples) - frame)
                wet = renderer.block(self.plan, frame, count)
                if renderer.processor.plan.mode == 'iir':
                    wet = processing.master(wet, 1.0).astype(np.float32)
                ready.append(wet)
                frame += count
        except Exception as error:
            if not stop.is_set():
                self.error = str(error) or type(error).__name__

    def _callback(self, outdata, frames, time_info, status):
        if self.prepared is None:
            return super()._callback(outdata, frames, time_info, status)
        if status.output_underflow:
            self.underruns += 1
        outdata.fill(0)
        if self.error:
            raise audio_api().CallbackAbort
        try:
            wet = self.prepared.popleft()
        except IndexError:
            return
        dry = self.program.dry[self.position:self.position + len(wet)]
        self._listen_to(outdata, dry, wet)
        if self.position >= len(self.program.dry):
            raise audio_api().CallbackStop

    def _listen_to(self, outdata, dry, wet):
        count = len(dry)
        bypass, volume = self.listen
        target = 0.0 if bypass else 1.0
        step = np.arange(1, count + 1, dtype=np.float32)
        change = np.exp(-step / (.015 * self.plan.rate))
        level = volume + (self.gain - volume) * change
        mix = target + (self.wet - target) * change
        outdata[:count] = (dry + (wet - dry) * mix[:, None]) * level[:, None]
        self.gain, self.wet = float(level[-1]), float(mix[-1])
        if np.abs(outdata[:count]).max() > 1:
            self.clipped_blocks += 1
            np.clip(outdata, -1, 1, out=outdata)
        self.position += count
        self.monitor.write(np.column_stack((dry, wet)))


def export_equalizer(path, samples, plan, processing=None):
    path = Path(path)
    staged = path.with_name(f'.{path.stem}.{identifier()}.wav')
    state = EqState(plan, samples, processing=processing)
    try:
        with sf.SoundFile(staged, 'w', plan.rate, 2, subtype='PCM_24', format='WAV') as output:
            for position in range(0, len(samples), 16384):
                data = state.process(position, min(16384, len(samples) - position))
                if processing is not None and plan.mode == 'iir':
                    data = processing.fir(data, (1.0,))
                output.write(data)
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)
