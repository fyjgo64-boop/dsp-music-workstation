from binascii import crc_hqx
from struct import Struct
from time import monotonic

import numpy as np
import serial

from .scope import ARB_POINTS, COLUMNS, FORMULA_WAVE, RATE, ScopeFrame
from .uart import BAUD_RATE


CONFIG = b'\xA9\x53'
FORMULA = b'\xA9\x57'
TRACE = b'\x53\xA9'
SETTINGS = Struct('<BBIhhHHBhhHHHHHBH')
REPORT = Struct('<BBHBH')
OBSERVATIONS = 128
TELEMETRY_DECIMATION = 4
REPORT_SIZE = 2 + REPORT.size + OBSERVATIONS * 4 + 2


def configure_frame(sequence, settings, *, commit_formula=False):
    formula = settings.waveform == FORMULA_WAVE
    shape = 0 if formula else settings.waveform
    flags = (shape | int(settings.enabled) << 2 | int(settings.running) << 3
             | int(formula) << 4 | int(formula and commit_formula) << 5)
    trigger = settings.trigger
    trigger_flags = int(trigger.kind) | int(trigger.sweep) << 3 | trigger.source << 5

    def ticks(ms):
        return round(RATE * ms / 1000)

    body = SETTINGS.pack(sequence, flags, round(2 ** 32 * settings.frequency / RATE),
                         round(settings.amplitude * 32767), round(settings.offset * 32767),
                         round(settings.duty * 65536), max(1, round(settings.alpha * 32767)),
                         settings.stride, round(trigger.level * 32767), round(trigger.upper * 32767),
                         round(trigger.hysteresis * 32767 / 2), ticks(trigger.pulse_min_ms),
                         ticks(trigger.pulse_max_ms), ticks(trigger.holdoff_ms), trigger.pre_columns(COLUMNS),
                         trigger_flags, trigger.arm)
    return CONFIG + body + crc_hqx(body, 0xFFFF).to_bytes(2, 'little')


def formula_frame(sequence, settings):
    samples = settings.formula.period(ARB_POINTS, rate=RATE, frequency=settings.frequency,
                                      amplitude=settings.amplitude)
    np.add(samples, settings.offset, out=samples)
    np.clip(samples, -1, 1, out=samples)
    body = bytes((sequence,)) + np.rint(samples * 32767).astype('<i2').tobytes()
    return FORMULA + body + crc_hqx(body, 0xFFFF).to_bytes(2, 'little')


class TraceDecoder:
    def __init__(self):
        self.data = bytearray()

    def feed(self, chunk):
        self.data.extend(chunk)
        while True:
            position = self.data.find(TRACE)
            if position == -1:
                self.data[:] = self.data[-1:] if self.data.endswith(TRACE[:1]) else b''
                return
            del self.data[:position]
            if len(self.data) < REPORT_SIZE:
                return
            packet = bytes(self.data[:REPORT_SIZE])
            body = packet[2:-2]
            if crc_hqx(body, 0xFFFF) != int.from_bytes(packet[-2:], 'little'):
                del self.data[0]
                continue
            del self.data[:REPORT_SIZE]
            sequence, flags, capture, stride, trigger_column = REPORT.unpack_from(body)
            if stride:
                samples = np.frombuffer(body, '<i2', offset=REPORT.size).reshape(-1, 2)
                yield sequence, flags, capture, stride, trigger_column, samples


class HardwareScope:
    def __init__(self, port):
        if not port:
            raise ValueError('请选择 ACG720 的 J2 串口')
        self.serial = serial.Serial(port, BAUD_RATE, timeout=0.06, write_timeout=0.25)
        self.decoder = TraceDecoder()
        self.sequence = 0
        self.settings = None
        self.frame = None
        self.formula_key = None
        self.last_capture = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.serial.close()

    def read(self, settings, stop):
        formula = settings.waveform == FORMULA_WAVE
        key = (settings.formula, settings.frequency, settings.amplitude, settings.offset) if formula else None
        if settings != self.settings:
            self.sequence = (self.sequence + 1) & 255
            upload = formula and key != self.formula_key
            packet = formula_frame(self.sequence, settings) if upload else b''
            packet += configure_frame(self.sequence, settings, commit_formula=upload)
            self.serial.reset_input_buffer()
            self.decoder.data.clear()
            if self.serial.write(packet) != len(packet):
                raise OSError('ACG720 配置帧发送不完整')
            self.settings = settings
        deadline = monotonic() + 1.2
        while not stop.is_set() and monotonic() < deadline:
            chunk = self.serial.read(min(1024, max(1, self.serial.in_waiting)))
            for acknowledgment, flags, capture, stride, trigger_column, samples in self.decoder.feed(chunk):
                if acknowledgment != self.sequence or bool(flags & 16) != formula:
                    continue
                if formula:
                    self.formula_key = key
                signature = (capture, flags)
                if flags & 1 and signature != self.last_capture:
                    self.last_capture = signature
                    aligned = bool(flags & 2)
                    self.frame = ScopeFrame(samples.astype(np.float32) / 32767,
                                            RATE / (stride * TELEMETRY_DECIMATION), capture,
                                            0, aligned=aligned, hdmi=bool(flags & 4),
                                            trigger_index=trigger_column / TELEMETRY_DECIMATION if aligned else None,
                                            single_done=bool(flags & 8))
                return self.frame
        if not stop.is_set():
            if formula:
                raise TimeoutError('ACG720 未确认公式波表，请核对 J2 和支持公式的 SRAM 固件')
            raise TimeoutError('ACG720 实时帧超时，请核对 J2 串口和新版 SRAM 固件')
        return self.frame
