from dataclasses import dataclass

import numpy as np
from scipy import signal


WINDOWS = {'Hamming': 'hamming', 'Hann': 'hann', 'Blackman': 'blackman', '矩形窗': 'boxcar'}


def channels(samples, dtype=np.float64):
    data = np.asarray(samples, dtype=dtype)
    if data.ndim == 1:
        data = data[:, None]
    if data.ndim != 2 or not all(data.shape) or not np.isfinite(data).all():
        raise ValueError('音频必须是非空、有限的样本 × 声道矩阵')
    return np.ascontiguousarray(data)


def tones(frequencies, sample_rate, count, *, centered=False):
    frequencies = np.asarray(frequencies, dtype=np.float64)
    time = np.arange(count, dtype=np.float64)
    if centered:
        time -= (count - 1) / 2
    time /= sample_rate
    phases = 2 * np.pi * time[:, None] * frequencies
    return time, 0.8 * np.cos(phases).mean(axis=1)


def lowpass(sample_rate, cutoff, order, window):
    if not 0 < cutoff < sample_rate / 2:
        raise ValueError('截止频率必须小于采样率的一半')
    if order < 2 or order % 2:
        raise ValueError('线性相位实验使用正偶数阶 FIR')
    return signal.firwin(order + 1, cutoff, window=window, fs=sample_rate)


def spectrum(samples, sample_rate, fft_size=None, *, per_channel=False):
    data = channels(samples)
    n = len(data)
    fft_size = n if fft_size is None else int(fft_size)
    if fft_size < n:
        raise ValueError('FFT 点数须大于或等于实采点数')
    window = signal.windows.hann(n, sym=False)
    amplitude = 2 * np.abs(np.fft.rfft(data * window[:, None], fft_size, axis=0)) / window.sum()
    amplitude[0] *= 0.5
    if fft_size % 2 == 0:
        amplitude[-1] *= 0.5
    magnitude = amplitude if per_channel else np.sqrt(np.mean(amplitude ** 2, axis=1))
    return np.fft.rfftfreq(fft_size, 1 / sample_rate), magnitude_db(magnitude)


def magnitude_db(values):
    return 20 * np.log10(np.maximum(np.abs(values), 1e-7))


def close_tone_record(sample_rate, count):
    return tones([1000, 1030], sample_rate, count, centered=True)


def complementary_filters(sample_rate, low_hz, high_hz, order, window):
    if not 0 < low_hz < high_hz < sample_rate / 2:
        raise ValueError('两个分频点必须递增，并且都低于奈奎斯特频率')
    lo = lowpass(sample_rate, low_hz, order, window)
    upper_lo = lowpass(sample_rate, high_hz, order, window)
    delayed = np.zeros(order + 1)
    delayed[order // 2] = 1
    return lo, upper_lo - lo, delayed - upper_lo


@dataclass(frozen=True)
class AudioProgram:
    sample_rate: int
    crossover: tuple[float, float]
    delay_samples: int
    dry: np.ndarray
    bands: tuple[np.ndarray, np.ndarray, np.ndarray]


def prepare_program(samples, sample_rate, low_hz=250, high_hz=4000, order=1024,
                    window='hamming', *, processing=None):
    dry = channels(samples, np.float32)
    lo, mid, _ = complementary_filters(sample_rate, low_hz, high_hz, order, window)
    delay = order // 2
    # For file playback, remove the common FIR delay before starting all tracks.
    aligned = slice(delay, delay + len(dry))
    if processing is None or processing.kind == 'fpga':
        if processing is not None:
            calibrated = processing.fir(np.column_stack((lo, lo + mid)), (1.0,))
            lo, upper = calibrated.T
        else:
            upper = lo + mid
        low_band = signal.oaconvolve(dry, lo.astype(np.float32)[:, None], axes=0)[aligned].copy()
        upper_low = signal.oaconvolve(dry, upper.astype(np.float32)[:, None], axes=0)[aligned]
    else:
        padded = np.pad(dry, ((0, delay), (0, 0)))
        low_band = processing.fir(padded, lo)[aligned].astype(np.float32)
        upper_low = processing.fir(padded, lo + mid)[aligned].astype(np.float32)
    bands = (low_band, upper_low - low_band, dry - upper_low)
    return AudioProgram(sample_rate, (low_hz, high_hz), delay, dry, bands)


def preview_waveform(samples, sample_rate, pixels=2200):
    data = samples[:, 0]
    if len(data) <= pixels:
        return np.arange(len(data)) / sample_rate, data
    # Preserve extrema so short peaks remain visible in long files.
    width = max(1, int(np.ceil(len(data) / pixels)))
    edges = np.arange(0, len(data), width)
    low = np.minimum.reduceat(data, edges)
    high = np.maximum.reduceat(data, edges)
    y = np.column_stack((low, high)).ravel()
    return np.repeat(edges, 2) / sample_rate, y
