import math

import numpy as np
import soundfile as sf

from .dsp import prepare_program
from .sound_io import AudioDeviceError, audio_api, audio_operation


def load_program(path, low_hz, high_hz, order=1024, window='hamming', *, adjust_crossover=False, processing=None):
    samples, fs = sf.read(path, dtype='float32', always_2d=True)
    if adjust_crossover and high_hz >= fs / 2:
        high_hz = round(fs * 0.45, 1)
        low_hz = min(low_hz, round(high_hz / 2, 1))
    return prepare_program(samples, fs, low_hz, high_hz, order, window, processing=processing)


def demo_samples():
    fs = 48000
    duration = 6
    time = np.arange(fs * duration) / fs
    fade = np.minimum(1, np.minimum(time, duration - time) / 0.08)
    pulse = 0.35 + 0.65 * np.maximum(0, np.cos(2 * np.pi * 2 * time)) ** 6
    low = 0.22 * pulse * np.sin(2 * np.pi * 110 * time)
    middle = 0.12 * np.sin(2 * np.pi * 660 * time) + 0.06 * np.sin(2 * np.pi * 1320 * time)
    high = 0.04 * pulse * np.sin(2 * np.pi * 5500 * time)
    samples = np.column_stack(((low + middle + high) * fade,
                               (low + middle - 0.6 * high) * fade))
    return samples, fs


def demo_program(low_hz=250, high_hz=4000, order=1024, window='hamming', *, processing=None):
    samples, fs = demo_samples()
    return prepare_program(samples, fs, low_hz, high_hz, order, window, processing=processing)


def formula_audio(formula, rate, frequency, amplitude, seconds):
    samples = np.empty((round(rate * seconds), 2), dtype=np.float32)
    for start in range(0, len(samples), 65536):
        count = min(65536, len(samples) - start)
        block = formula.sample_range(start, count, rate=rate, frequency=frequency, amplitude=amplitude)
        np.clip(block, -1, 1, out=block)
        samples[start:start + count] = block[:, None]
    return samples


class MonitorBuffer:
    def __init__(self, capacity, channels):
        self.samples = np.zeros((capacity, channels), dtype=np.float32)
        self.index = 0
        self.available = 0
        self.sequence = 0

    def write(self, samples):
        capacity = len(self.samples)
        data = samples[-capacity:]
        first = min(len(data), capacity - self.index)
        last = len(data) - first
        self.sequence += 1
        self.samples[self.index:self.index + first] = data[:first]
        if last:
            self.samples[:last] = data[first:]
        self.index = (self.index + len(data)) % capacity
        self.available = min(capacity, self.available + len(data))
        self.sequence += 1

    def snapshot(self):
        # The UI may retry rather than ask the audio callback to wait for a lock.
        for _ in range(2):
            seq = self.sequence
            if seq & 1:
                continue
            capacity = len(self.samples)
            n = self.available
            end = self.index
            if not n:
                return None
            start = (end - n) % capacity
            first = min(n, capacity - start)
            result = np.empty((n, self.samples.shape[1]), dtype=np.float32)
            result[:first] = self.samples[start:start + first]
            result[first:] = self.samples[:n - first]
            if seq == self.sequence:
                return result
        return None


class AudioPlayer:
    blocksize = 512

    def __init__(self, program):
        self.program = program
        self.position = 0
        self.clipped_blocks = 0
        self.underruns = 0
        self.stream = None
        self.source = (program.dry, *program.bands)
        self.targets = (0.0, 1.0, 1.0, 1.0)
        self.gains = list(self.targets)
        channel_count = program.dry.shape[1]
        self.scratch = np.empty((self.blocksize, channel_count), dtype=np.float32)
        self.ramp = np.empty(self.blocksize, dtype=np.float32)
        sample_span = np.arange(1, self.blocksize + 1, dtype=np.float32)
        self.decay = np.exp(-sample_span / (0.02 * program.sample_rate))
        self.monitor = MonitorBuffer(4096, 2 * channel_count)

    @property
    def active(self):
        return self.stream is not None and self.stream.active

    def set_gains(self, bands_db, master_db, *, bypass=False, solo=None, muted=()):
        master = math.pow(10.0, master_db / 20)
        if bypass:
            self.targets = (master, 0.0, 0.0, 0.0)
        else:
            self.targets = (0.0, *(master * math.pow(10.0, db / 20)
                                   if (solo is None or solo == index) and index not in muted else 0.0
                                   for index, db in enumerate(bands_db)))
        if not self.active:
            self.gains = list(self.targets)

    def start(self):
        if self.active:
            return
        if self.position >= len(self.program.dry):
            self.position = 0
            self.monitor = MonitorBuffer(4096, 2 * self.program.dry.shape[1])
        try:
            with audio_operation() as sd:
                if self.stream is None:
                    self.stream = sd.OutputStream(samplerate=self.program.sample_rate,
                                                  channels=self.program.dry.shape[1],
                                                  dtype='float32', blocksize=self.blocksize,
                                                  callback=self._callback)
                elif not self.stream.stopped:
                    self.stream.stop()
                self.stream.start()
        except AudioDeviceError:
            self.close()
            raise

    def pause(self):
        if self.active:
            with audio_operation():
                self.stream.stop()

    def rewind(self):
        self.pause()
        self.position = 0
        self.monitor = MonitorBuffer(4096, 2 * self.program.dry.shape[1])

    def close(self):
        if self.stream is not None:
            try:
                with audio_operation():
                    self.stream.close()
            finally:
                self.stream = None

    def _callback(self, outdata, frames, time_info, status):
        if status.output_underflow:
            self.underruns += 1
        self.render(outdata)
        if self.position >= len(self.program.dry):
            raise audio_api().CallbackStop

    def render(self, outdata):
        outdata.fill(0)
        count = min(len(outdata), len(self.program.dry) - self.position)
        targets = self.targets
        for offset in range(0, count, self.blocksize):
            n = min(self.blocksize, count - offset)
            pos = self.position + offset
            mix = outdata[offset:offset+n]
            for i, track in enumerate(self.source):
                ramp = self.ramp[:n]
                np.multiply(self.decay[:n], self.gains[i] - targets[i], out=ramp)
                np.add(ramp, targets[i], out=ramp)
                np.multiply(track[pos:pos+n], ramp[:, None], out=self.scratch[:n])
                np.add(mix, self.scratch[:n], out=mix)
                self.gains[i] = float(ramp[-1])
        if count and (outdata.max() > 1.0 or outdata.min() < -1.0):
            self.clipped_blocks += 1
            np.clip(outdata, -1.0, 1.0, out=outdata)
        if count:
            start = self.position
            self.monitor.write(np.column_stack((self.program.dry[start:start + count], outdata[:count])))
            self.position += count
