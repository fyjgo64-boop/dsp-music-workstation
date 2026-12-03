from collections import deque
from ctypes import Structure, POINTER, byref, c_size_t, c_void_p, c_wchar, cast, sizeof
from ctypes.wintypes import DWORD, UINT, WORD
from dataclasses import replace
import sys
from time import perf_counter

from .studio_model import Note


class _InputCaps(Structure):
    _fields_ = [('manufacturer', WORD), ('product', WORD), ('version', DWORD),
                ('name', c_wchar * 32), ('support', DWORD)]


def _winmm():
    from ctypes import WinDLL

    return WinDLL('winmm')


def midi_inputs():
    if sys.platform != 'win32':
        return []
    midi = _winmm()
    midi.midiInGetDevCapsW.argtypes = [c_size_t, POINTER(_InputCaps), UINT]
    result = []
    for index in range(midi.midiInGetNumDevs()):
        caps = _InputCaps()
        if midi.midiInGetDevCapsW(index, byref(caps), sizeof(caps)) == 0:
            result.append((index, caps.name))
    return result


class MidiInput:
    def __init__(self, index):
        from ctypes import WINFUNCTYPE

        self.library = _winmm()
        self.queue = deque(maxlen=4096)
        self.handle = c_void_p()
        callback = WINFUNCTYPE(None, c_void_p, UINT, c_size_t, c_size_t, c_size_t)
        self.callback = callback(self._receive)
        open_input = self.library.midiInOpen
        open_input.argtypes = [POINTER(c_void_p), UINT, c_size_t, c_size_t, DWORD]
        code = open_input(byref(self.handle), index, cast(self.callback, c_void_p).value, 0, 0x30000)
        if code:
            raise OSError(f'MIDI 输入打开失败 (WinMM {code})')
        code = self.library.midiInStart(self.handle)
        if code:
            self.close()
            raise OSError(f'MIDI 输入启动失败 (WinMM {code})')

    def _receive(self, handle, message, _, data, timestamp):
        if message == 0x3C3:
            kind = data & 0xF0
            if kind in (0x80, 0x90):
                key = (data >> 8) & 127
                velocity = (data >> 16) & 127 if kind == 0x90 else 0
                self.queue.append((key, velocity, perf_counter()))

    def close(self):
        if self.handle.value is not None:
            self.library.midiInStop(self.handle)
            self.library.midiInReset(self.handle)
            self.library.midiInClose(self.handle)
            self.handle = c_void_p()


def quantize(notes, grid):
    return tuple(replace(note, start=round(note.start / grid) * grid) for note in notes)


class MidiTake:
    def __init__(self):
        self.pending = {}
        self.notes = []

    def event(self, key, velocity, frame):
        previous = self.pending.pop(key, None)
        if previous is not None:
            start, intensity = previous
            self.notes.append(Note(start, max(1, frame - start), key, intensity))
        if velocity:
            self.pending[key] = (frame, velocity)

    def finish(self, frame):
        for key in tuple(self.pending):
            self.event(key, 0, frame)
        return tuple(sorted(self.notes, key=lambda note: note.start))
