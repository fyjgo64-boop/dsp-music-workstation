from binascii import crc_hqx
from dataclasses import dataclass
from struct import unpack_from
from time import monotonic

import serial
from serial.tools import list_ports


BAUD_RATE = 230400
COMMAND_HEADER = b"\xA8\xC3"
STATUS_HEADER = b"\xD5\x6E"
STATUS_LENGTHS = {b"\xD4\x6E": 26, STATUS_HEADER: 35}


def make_command(operation, sequence, payload=b""):
    if len(payload) > 8:
        raise ValueError("ACG720 命令参数不能超过 8 字节")
    body = bytes((operation, sequence)) + payload.ljust(8, b"\0")
    return COMMAND_HEADER + body + crc_hqx(body, 0xFFFF).to_bytes(2, "little")


@dataclass(frozen=True)
class Profile:
    analog: bool
    half_rate: bool
    near_tones: bool
    observation: int
    rectangular: bool

    def __post_init__(self):
        if not 0 <= self.observation <= 4:
            raise ValueError("无效的 ACG720 频谱观测档位")

    @property
    def signal_bits(self):
        return (int(self.analog) << 6 | int(self.half_rate) << 5 |
                int(self.near_tones) << 3 | self.observation)


@dataclass(frozen=True)
class BoardStatus:
    acknowledgment: int
    flags: int
    state: int
    captures: int
    fir_revision: int
    experiment: int
    frame: bytes

    @property
    def profile(self):
        bits = self.experiment
        return Profile(bool(bits & 64), bool(bits & 32), bool(bits & 8),
                       bits & 7, bool(bits & 16))

    @property
    def custom_fir(self):
        return bool(self.flags & 16)


class StatusDecoder:
    def __init__(self):
        self.pending = bytearray()

    def feed(self, data):
        self.pending.extend(data)
        statuses = []
        while len(self.pending) >= 2:
            length = STATUS_LENGTHS.get(bytes(self.pending[:2]))
            if length is None:
                del self.pending[0]
                continue
            if len(self.pending) < length:
                break
            raw = bytes(self.pending[:length])
            body = raw[2:-2]
            if not body[1] & 0x80 or (body[9] & 7) > 4 or crc_hqx(body, 0xFFFF) != int.from_bytes(raw[-2:], "little"):
                del self.pending[0]
                continue
            del self.pending[:length]
            statuses.append(BoardStatus(body[0], body[1], body[2], unpack_from("<H", body, 3)[0],
                                        body[5], body[9], raw))
        return statuses


def ports():
    return [(port.device, port.description) for port in sorted(list_ports.comports())]


class SimulatedBoard:
    def __init__(self):
        self.pending = bytearray()
        self.ack = 0
        self.captures = 0
        self.fir_revision = 0
        self.experiment = 3

    def write(self, frame):
        body = frame[2:-2]
        if (len(frame) == 14 and frame.startswith(COMMAND_HEADER) and
                crc_hqx(body, 0xFFFF) == int.from_bytes(frame[-2:], "little")):
            op, seq, mode, window = body[:4]
            if op == 1 and mode < 128 and (mode & 7) <= 4:
                self.experiment = mode
                self.ack = seq
            elif op == 4 and mode == 0xFF:
                self.experiment = (self.experiment & ~16) | ((window & 1) << 4)
                self.fir_revision = seq
                self.ack = seq
        return len(frame)

    def read(self, count):
        if not self.pending:
            self.captures = (self.captures + 1) % 65536
            body = bytearray(31)
            body[0:3] = bytes((self.ack, 0xC0 | (self.experiment >> 3), 2))
            body[3:5] = self.captures.to_bytes(2, "little")
            body[5] = self.fir_revision
            body[9] = self.experiment
            self.pending.extend(STATUS_HEADER + body + crc_hqx(body, 0xFFFF).to_bytes(2, "little"))
        response = bytes(self.pending[:count])
        del self.pending[:count]
        return response

    def close(self):
        self.pending.clear()


class BoardLink:
    def __init__(self, port):
        self.label = "ACG720 模拟板" if port is None else port
        self.serial = SimulatedBoard() if port is None else serial.Serial(
            port, baudrate=BAUD_RATE, timeout=0.10, write_timeout=0.8,
            bytesize=serial.EIGHTBITS, parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_ONE,
        )
        self.decoder = StatusDecoder()
        self.last_tx = b""
        try:
            self.status = self.read_status()
        except (OSError, RuntimeError, TimeoutError):
            self.serial.close()
            raise
        self.sequence = self.status.acknowledgment

    def read_status(self, acknowledgment=None):
        deadline = monotonic() + 1.5
        while monotonic() < deadline:
            for state in self.decoder.feed(self.serial.read(96)):
                if acknowledgment is None or state.acknowledgment == acknowledgment:
                    self.status = state
                    return state
        if acknowledgment is None:
            raise TimeoutError("等待 ACG720 状态帧超时，请核对 J2 串口和板载固件")
        raise TimeoutError(f"等待 ACG720 序号 {acknowledgment} 应答超时")

    def _transaction(self, operation, payload):
        self.sequence = (self.sequence + 1) % 256
        frame = make_command(operation, self.sequence, payload)
        self.last_tx = frame
        if self.serial.write(frame) != len(frame):
            raise OSError("串口命令未写完整")
        return self.read_status(self.sequence)

    def configure(self, profile):
        mode = profile.signal_bits | (self.status.experiment & 16)
        self._transaction(1, bytes((mode,)))
        return self._transaction(4, bytes((0xFF, int(profile.rectangular))))

    def close(self):
        self.serial.close()
