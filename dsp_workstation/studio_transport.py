from collections import defaultdict, deque
from dataclasses import dataclass
from threading import Event, Thread
from time import perf_counter

import numpy as np

from .audio import MonitorBuffer
from .sound_io import AudioDeviceError, audio_api, audio_operation
from .studio_mix import Mixer, amplitude
from .studio_model import Clip, identifier


BUFFER = 512


@dataclass(frozen=True)
class AudioPacket:
    generation: int
    position: int
    clock: int
    spans: tuple
    meters: dict
    samples: np.ndarray
    ended: bool


class InputAlignment:
    def __init__(self):
        self.timeline = deque(maxlen=512)

    def spans(self, packet, latency, count):
        start = packet.clock - sum(span[2] for span in packet.spans)
        for position, offset, width, cycle in packet.spans:
            self.timeline.append((start + offset, position, width, cycle))
        first = start - latency
        last = first + count
        spans = []
        for clock, position, width, cycle in reversed(self.timeline):
            if clock + width <= first:
                break
            left, right = max(first, clock), min(last, clock + width)
            if left < right:
                spans.append((position + left - clock, left - first, right - left, cycle))
        return tuple(reversed(spans))


class TakeWriter:
    """Preallocated input buffers move from the audio callback to a disk writer."""

    def __init__(self, pool, tracks, channels, punch=None):
        self.pool = pool
        self.tracks = tracks
        self.punch = punch
        self.buffers = np.empty((64, BUFFER, channels), dtype=np.float32)
        self.free = deque(range(len(self.buffers)))
        self.pending = deque()
        self.dropped = 0
        self.signal, self.stop = Event(), Event()
        self.takes = defaultdict(list)
        self.files = {}
        self.error = ''
        self.worker = Thread(target=self._write, name='Studio take writer', daemon=True)
        self.worker.start()

    def capture(self, audio, spans):
        if not spans:
            return
        try:
            slot = self.free.popleft()
        except IndexError:
            self.dropped += len(audio)
            return
        np.copyto(self.buffers[slot, :len(audio)], audio)
        self.pending.append((slot, spans))
        self.signal.set()

    def _write(self):
        try:
            while not self.stop.is_set() or self.pending:
                try:
                    slot, spans = self.pending.popleft()
                except IndexError:
                    self.signal.wait(0.04)
                    self.signal.clear()
                    continue
                for start, offset, count, cycle in spans:
                    end = start + count
                    if self.punch is not None:
                        left = max(start, self.punch[0])
                        end = min(end, self.punch[1])
                        offset += left - start
                        start = left
                    if end > start:
                        self._append(self.buffers[slot, offset:offset + end - start], start, cycle)
                self.free.append(slot)
        except Exception as error:
            self.error = str(error)
        finally:
            for track_id in tuple(self.files):
                self._finish_file(track_id)

    def _append(self, input_frames, start, cycle):
        for track in self.tracks:
            current = self.files.get(track.id)
            if current is None or current[3] != cycle or current[2] != start:
                if current is not None:
                    self._finish_file(track.id)
                asset = identifier()
                path = self.pool.root / self.pool._filename(asset)
                current = (path.open('wb'), path, start, cycle, asset, start)
            stream, path, _, _, asset, first = current
            channel = track.input_channel
            if track.stereo_input and channel + 1 < input_frames.shape[1]:
                samples = input_frames[:, channel:channel + 2]
            else:
                samples = np.repeat(input_frames[:, channel:channel + 1], 2, axis=1)
            stream.write(np.ascontiguousarray(samples, dtype='<f4').tobytes())
            self.files[track.id] = (stream, path, start + len(input_frames), cycle, asset, first)

    def _finish_file(self, track_id):
        stream, path, end, _, asset, start = self.files.pop(track_id)
        stream.close()
        self.pool.register(path, asset)
        self.takes[track_id].append((start, end - start, asset))

    def finish(self):
        self.stop.set()
        self.signal.set()
        self.worker.join()
        recorded = {}
        for track, takes in self.takes.items():
            by_start = defaultdict(list)
            for take in takes:
                by_start[take[0]].append(take)
                self.pool.preview(take[2])
            recorded[track] = []
            for start, group in by_start.items():
                _, length, asset = max(reversed(group), key=lambda take: take[1])
                recorded[track].append(Clip('录音', start, length, asset=asset,
                                            takes=tuple(take[2] for take in group)))
        return recorded


class StudioTransport:
    def __init__(self):
        self.stream = None
        self.worker = None
        self.recording = None
        self.project = None
        self.launches = {}
        self.position = 0
        self.clock = 0
        self.callback_time = 0.0
        self.meters = {}
        self.error = ''
        self.underruns = 0
        self.ended = False
        self.request = (0, 0)
        self.ready = deque()
        self.stop = Event()
        self.wake = Event()
        self.monitor = ()
        self.output_history = MonitorBuffer(2048, 2)
        self.alignment = InputAlignment()

    @property
    def active(self):
        return self.stream is not None

    def play(self, project, pool, *, device=(None, None), record=False, punch=False, processing=None):
        if self.active:
            return
        self.stop = Event()
        self.wake = Event()
        self.ready.clear()
        self.error = ''
        self.meters = {}
        self.underruns = 0
        self.ended = False
        self.clock = 0
        self.launches = {}
        self.project = project
        self.alignment = InputAlignment()
        self.seek(self.position)
        self.output_history = MonitorBuffer(2048, 2)
        tracks = tuple(track for track in project.tracks if track.kind == 'audio')
        record_tracks = tuple(track for track in tracks if record and track.armed)
        monitor_tracks = tuple(track for track in tracks if track.monitor and not track.mute)
        self.monitor = ()
        sd = audio_api()
        try:
            if record_tracks or monitor_tracks:
                available = int(sd.query_devices(device[0], 'input')['max_input_channels'])
                needed = max(track.input_channel + (2 if track.stereo_input else 1)
                             for track in (*record_tracks, *monitor_tracks))
                if needed > available:
                    raise ValueError(f'已选输入设备只有 {available} 个声道')
                self.monitor = tuple((track.input_channel, track.stereo_input, amplitude(track.gain))
                                     for track in monitor_tracks)
                if record_tracks:
                    self.recording = TakeWriter(pool, record_tracks, needed, project.loop if punch else None)
                self.stream = sd.Stream(samplerate=project.rate, blocksize=BUFFER, device=device,
                                        channels=(needed, 2), dtype='float32', callback=self._duplex)
            else:
                self.stream = sd.OutputStream(samplerate=project.rate, blocksize=BUFFER, device=device[1],
                                              channels=2, dtype='float32', callback=self._output)
            self.worker = Thread(target=self._produce, args=(pool, record, processing), name='Studio render', daemon=True)
            self.worker.start()
            self.stream.start()
        except sd.PortAudioError as error:
            self.close()
            raise AudioDeviceError(str(error)) from error
        except Exception:
            self.close()
            raise

    def seek(self, position):
        self.position = max(0, position)
        self.request = self.request[0] + 1, self.position
        self.wake.set()

    def launch(self, track, clip):
        bar = self.project.beat * self.project.beats_per_bar
        start = round((int((self.clock + BUFFER * 3) / bar) + 1) * bar)
        self.launches = self.launches | {track.id: (start, clip)}
        return start

    def return_to_arrangement(self):
        self.launches = {}

    def _output(self, output, frames, time_info, status):
        self._consume(output, status)
        self.output_history.write(output)

    def _duplex(self, inputs, output, frames, time_info, status):
        packet = self._consume(output, status)
        if packet is not None and self.recording is not None:
            latency = round(max(0, time_info.outputBufferDacTime - time_info.inputBufferAdcTime) * self.project.rate)
            self.recording.capture(inputs, self.alignment.spans(packet, latency, frames))
        for channel, stereo, gain in self.monitor:
            monitored = inputs[:, channel:channel + (2 if stereo else 1)]
            output += monitored * gain
        if self.monitor:
            np.clip(output, -1, 1, out=output)
        self.output_history.write(output)

    def _consume(self, output, status):
        generation = self.request[0]
        if status.output_underflow or status.input_overflow:
            self.underruns += 1
        while True:
            try:
                packet = self.ready.popleft()
            except IndexError:
                output.fill(0)
                if self.callback_time and not self.ended:
                    self.underruns += 1
                self.wake.set()
                return None
            if generation == packet.generation:
                np.copyto(output, packet.samples)
                self.position = packet.position
                self.clock = packet.clock
                self.callback_time = perf_counter()
                self.meters = packet.meters
                self.ended = packet.ended
                self.wake.set()
                return packet

    def _produce(self, pool, recording, processing=None):
        try:
            mixer = Mixer(self.project, pool, processing)
            clock = cycle = position = 0
            generation = -1
            ended = False
            while not self.stop.is_set():
                request, location = self.request
                if request != generation:
                    position, generation = location, request
                    ended = False
                    mixer.reset()
                if len(self.ready) >= 3 or ended:
                    self.wake.wait(0.01)
                    self.wake.clear()
                    continue
                project = self.project
                mixer.update(project)
                mixer.update_launches(self.launches)
                packet, cycle = self._render(mixer, generation, position, clock, cycle, recording)
                self.ready.append(packet)
                position, clock, ended = packet.position, packet.clock, packet.ended
        except Exception as error:
            self.error = str(error) or type(error).__name__

    def _render(self, mixer, generation, position, clock, cycle, recording):
        project = mixer.project
        loop_start, loop_end = project.loop
        limit = max(mixer.end + project.rate, project.rate) if not project.looping else loop_end
        if project.looping and position >= limit:
            position = loop_start
        if recording or self.launches:
            if not project.looping:
                limit = position + BUFFER
        output = np.zeros((BUFFER, 2), dtype=np.float32)
        offset = 0
        spans, meters = [], {}
        while offset < BUFFER and position < limit:
            count = min(BUFFER - offset, limit - position)
            mixed = mixer.render(position, count, live_clock=clock + offset, playback=True)
            output[offset:offset + count] = mixed.samples
            for track, peak in mixed.meters.items():
                meters[track] = max(peak, meters.get(track, 0))
            spans.append((position, offset, count, cycle))
            position += count
            offset += count
            if project.looping and position >= loop_end:
                position = loop_start
                cycle += 1
        np.clip(output, -1, 1, out=output)
        ended = position >= limit and not (recording or project.looping or self.launches)
        return AudioPacket(generation, position, clock + offset, tuple(spans), meters, output, ended), cycle

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.stream is not None:
            try:
                with audio_operation():
                    self.stream.close()
            finally:
                self.stream = None
        if self.worker is not None:
            self.worker.join()
            self.worker = None
        self.ready.clear()
        self.callback_time = 0.0
        if self.recording is None:
            return {}, ''
        recorder, self.recording = self.recording, None
        takes = recorder.finish()
        error = recorder.error or (f'录音丢失 {recorder.dropped} 个输入样本' if recorder.dropped else '')
        return takes, error
