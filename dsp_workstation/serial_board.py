from binascii import crc_hqx
from threading import Condition, Event, Lock, Thread
from time import monotonic

import serial

from .uart import ports


SCOPE_BAUD = 2_000_000
TRACE = b'\x53\xa9'
TRACE_SIZE = 523
DSP_REQUEST = b'\xa9\x58'
DSP_RESPONSE = b'\x58\xa9'
DSP_MAGIC = b'DSP2'


def default_port():
    return next((port for port, label in ports() if any(chip in label.lower() for chip in ('ch340', 'ch341'))), None)


class BoardSerial:
    def __init__(self, port):
        self.port = port
        self.serial = serial.Serial(port, SCOPE_BAUD, timeout=.025, write_timeout=.25)
        self.changed = Condition()
        self.write_lock = Lock()
        self.dsp_lock = Lock()
        self.stop = Event()
        self.error = ''
        self.trace_serial = 0
        self.trace = None
        self.reply = None
        self.reader = Thread(target=self._receive, name=f'ACG720 {port}', daemon=True)
        self.reader.start()

    def _receive(self):
        buffer = bytearray()
        try:
            while not self.stop.is_set():
                buffer.extend(self.serial.read(min(2048, max(1, self.serial.in_waiting))))
                while len(buffer) >= 2:
                    trace, dsp = buffer.find(TRACE), buffer.find(DSP_RESPONSE)
                    positions = [index for index in (trace, dsp) if index >= 0]
                    if not positions:
                        del buffer[:-1]
                        break
                    lead = min(positions)
                    del buffer[:lead]
                    if buffer.startswith(TRACE):
                        size, body = TRACE_SIZE, 2
                    elif len(buffer) >= 4:
                        size, body = int.from_bytes(buffer[2:4], 'little') + 4, 4
                        if not 18 <= size <= 1426 or (len(buffer) >= 8 and buffer[4:8] != DSP_MAGIC):
                            del buffer[0]
                            continue
                    else:
                        break
                    if len(buffer) < size:
                        break
                    packet = bytes(buffer[:size])
                    if crc_hqx(packet[body:-2], 0xffff) != int.from_bytes(packet[-2:], 'little'):
                        del buffer[0]
                        continue
                    del buffer[:size]
                    with self.changed:
                        if body == 2:
                            self.trace_serial += 1
                            self.trace = packet
                        else:
                            self.reply = packet[4:-2]
                        self.changed.notify_all()
        except (OSError, serial.SerialException, TypeError) as error:
            if not self.stop.is_set():
                with self.changed:
                    self.error = str(error) or 'ACG720 串口读取失败'
                    self.changed.notify_all()

    def send(self, data):
        with self.write_lock:
            if self.serial.write(data) != len(data):
                raise OSError('ACG720 串口写入不完整')

    def next_trace(self, seen, stop, deadline):
        with self.changed:
            while not stop.is_set() and not self.stop.is_set():
                if self.error:
                    raise OSError(self.error)
                if self.trace_serial != seen:
                    return self.trace_serial, self.trace
                left = deadline - monotonic()
                if left <= 0:
                    break
                self.changed.wait(min(.05, left))
        return seen, None

    def calculate(self, header, words, outputs, stop):
        body = header + words
        framed = DSP_REQUEST + (len(body) + 2).to_bytes(2, 'little')
        framed += body + crc_hqx(body, 0xffff).to_bytes(2, 'little')
        with self.dsp_lock:
            for _ in range(6):
                if stop.is_set():
                    raise RuntimeError('FPGA 计算会话已结束')
                with self.changed:
                    self.reply = None
                self.send(framed)
                deadline = monotonic() + .09
                with self.changed:
                    while not stop.is_set():
                        if self.error:
                            raise OSError(self.error)
                        reply = self.reply
                        if reply and reply.startswith(header) and len(reply) == len(header) + outputs * 4:
                            return reply[len(header):]
                        left = deadline - monotonic()
                        if left <= 0:
                            break
                        self.changed.wait(min(.05, left))
        raise TimeoutError(f'ACG720 串口 {self.port} 未确认计算请求，请核对 J2 和板上固件')

    def close(self):
        self.stop.set()
        self.reader.join(timeout=.15)
        self.serial.close()


_links = {}
_lock = Lock()


def acquire_board(port):
    if not port:
        raise ValueError('请将 ACG720 的 J2 USB 串口接到电脑')
    with _lock:
        if port not in _links:
            _links[port] = BoardSerial(port), 0
        board, references = _links[port]
        _links[port] = board, references + 1
        return board


def release_board(board):
    with _lock:
        _, references = _links[board.port]
        if references == 1:
            board.close()
            del _links[board.port]
        else:
            _links[board.port] = board, references - 1
