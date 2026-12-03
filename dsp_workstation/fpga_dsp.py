from secrets import randbits
from struct import Struct

import numpy as np
from scipy.fft import irfft, next_fast_len, rfft
from .serial_board import DSP_MAGIC, acquire_board, default_port, release_board


HEADER = Struct('!4sIHH')
GAIN, COMPLEX_PRODUCT = 0, 1
Q = 2 ** 28
# Shorter UART bursts avoid repeated exchanges at the CH340's highest rate.
GAIN_POINTS = 240
COMPLEX_POINTS = 44


def fixed(samples, scale):
    return np.rint(np.asarray(samples) * (Q / scale)).astype('<i4')


def peak_scale(samples):
    return max(1.0, float(np.max(np.abs(samples))))


class FpgaDsp:
    """Send fixed-point PCM or spectral products through the ACG720 J2 UART."""

    def __init__(self, port, stop):
        self.stop = stop
        self.board = acquire_board(port or default_port())

    def _request(self, command, count, words, outputs):
        header = HEADER.pack(DSP_MAGIC, randbits(32), command, count)
        reply = self.board.calculate(header, words.tobytes(), outputs, self.stop)
        return np.frombuffer(reply, dtype='<i4')

    def fir(self, samples, coefficients):
        if len(coefficients) == 1:
            return self._gain(samples, float(coefficients[0]))
        size = next_fast_len(len(samples) + len(coefficients) - 1, real=True)
        signals = rfft(samples, n=size, axis=0)
        response = rfft(coefficients, n=size)
        products = self._complex_product(signals, response)
        return irfft(products, n=size, axis=0)[:len(samples)]

    def _gain(self, samples, gain):
        shape = samples.shape
        scale = peak_scale(samples)
        gain_scale = max(1.0, abs(gain))
        values = fixed(samples.ravel(), scale)
        gain_word = fixed([gain], gain_scale)
        result = np.empty(len(values), dtype=np.float64)
        for start in range(0, len(values), GAIN_POINTS):
            part = values[start:start + GAIN_POINTS]
            request = np.concatenate((gain_word, part))
            result[start:start + len(part)] = self._request(GAIN, len(part), request, len(part))
        result *= scale * gain_scale / Q
        return result.reshape(shape)

    def _complex_product(self, signals, response):
        rows, columns = signals.shape
        pairs = np.column_stack((signals.real.ravel(), signals.imag.ravel(),
                                 np.repeat(response.real, columns), np.repeat(response.imag, columns)))
        signal_scale = peak_scale(pairs[:, :2])
        response_scale = peak_scale(pairs[:, 2:])
        packed = fixed(pairs, np.array([signal_scale, signal_scale, response_scale, response_scale]))
        result = np.empty((rows * columns, 2), dtype=np.float64)
        for start in range(0, len(packed), COMPLEX_POINTS):
            part = packed[start:start + COMPLEX_POINTS]
            result[start:start + len(part)] = self._request(
                COMPLEX_PRODUCT, len(part), part, 2 * len(part)).reshape(-1, 2)
        result *= signal_scale * response_scale / Q
        return (result[:, 0] + 1j * result[:, 1]).reshape(rows, columns)

    def close(self):
        release_board(self.board)
