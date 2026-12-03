from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from math import ceil, cos, floor, pi, sin

import numpy as np
import pedalboard as pb


# The same stateful effects and sample-accurate mixer serve the audio stream
# and the offline bounce.
FX = {
    'HighpassFilter': ('高通', (('cutoff_frequency_hz', '频率 Hz', 20, 20000, 80),)),
    'LowpassFilter': ('低通', (('cutoff_frequency_hz', '频率 Hz', 20, 20000, 6000),)),
    'PeakFilter': ('钟形均衡', (('cutoff_frequency_hz', '中心 Hz', 20, 20000, 1200),
                          ('gain_db', '增益 dB', -24, 24, 0), ('q', 'Q', 0.1, 12, 0.707))),
    'Compressor': ('压缩', (('threshold_db', '阈值 dB', -60, 0, -18), ('ratio', '比率', 1, 20, 4),
                          ('attack_ms', '起动 ms', 0.1, 300, 10), ('release_ms', '释放 ms', 1, 1000, 100))),
    'NoiseGate': ('噪声门', (('threshold_db', '阈值 dB', -80, 0, -40), ('ratio', '比率', 1, 20, 8))),
    'Delay': ('延迟', (('delay_seconds', '时间 s', 0.01, 2, 0.25),
                     ('feedback', '反馈', 0, 0.9, 0.25), ('mix', '湿声', 0, 1, 0.25))),
    'Reverb': ('混响', (('room_size', '空间', 0, 1, 0.4), ('wet_level', '湿声', 0, 1, 0.25),
                      ('dry_level', '干声', 0, 1, 0.8), ('damping', '阻尼', 0, 1, 0.5))),
    'Chorus': ('合唱', (('rate_hz', '速率 Hz', 0.1, 20, 1), ('depth', '深度', 0, 1, 0.25),
                     ('mix', '湿声', 0, 1, 0.3))),
    'Limiter': ('限制器', (('threshold_db', '阈值 dB', -24, 0, -1),
                          ('release_ms', '释放 ms', 5, 1000, 100))),
}

INSTRUMENTS = {'keys': '电子琴', 'sine': '正弦合成器', 'saw': '锯齿合成器', 'drums': '电子鼓'}


def amplitude(db):
    return 10 ** (db / 20)


def effects_rack(specifications):
    effects = []
    for effect in specifications:
        if effect.enabled:
            controls = dict(effect.controls)
            if effect.kind == 'VST3':
                plugin = pb.load_plugin(effect.path, initialization_timeout=8)
                for name, value in controls.items():
                    if name in plugin.parameters:
                        plugin.parameters[name].raw_value = value
            elif effect.kind in FX:
                parameters = {name: controls.get(name, default) for name, _, _, _, default in FX[effect.kind][1]}
                plugin = getattr(pb, effect.kind)(**parameters)
            else:
                raise ValueError(f'未知效果器 {effect.kind}')
            effects.append(plugin)
    return pb.Pedalboard(effects)


class Intervals:
    def __init__(self, values, start, end):
        self.items = tuple(sorted(values, key=start))
        self.starts = tuple(start(value) for value in self.items)
        self.ends = np.maximum.accumulate(tuple(end(value) for value in self.items)).tolist()

    def overlapping(self, start, end):
        right = bisect_left(self.starts, end)
        left = bisect_right(self.ends, start, 0, right)
        return self.items[left:right]


class ClipMixer:
    def __init__(self, clip, pool, rate):
        self.clip = clip
        self.audio = pool.assets[clip.asset] if clip.asset else None
        self.notes = Intervals(clip.notes, lambda note: note.start,
                               lambda note: note.start + note.length + rate // 20)
        self.gain = amplitude(clip.gain)

    def mix(self, destination, frame, start, rate, instrument):
        clip = self.clip
        left = max(frame, start)
        right = min(frame + len(destination), start + clip.length)
        if left >= right:
            return
        relative = left - start
        source_from = relative + clip.offset
        source_to = source_from + right - left
        if self.audio is not None:
            samples = self.audio[source_from:source_to]
        else:
            samples = np.zeros((right - left, 1), dtype=np.float32)
            for note in self.notes.overlapping(source_from, source_to):
                start_note = max(note.start, source_from)
                end_note = min(source_to, note.start + note.length + rate // 20)
                if start_note < end_note:
                    indexes = np.arange(start_note - note.start, end_note - note.start)
                    signal = synth(indexes, note, rate, instrument)
                    samples[start_note - source_from:end_note - source_from, 0] += signal
        if clip.fade_in or clip.fade_out:
            indices = np.arange(relative, relative + len(samples))
            ramp = np.full(len(samples), self.gain)
            if clip.fade_in:
                ramp *= np.sin(np.minimum(1, indices / clip.fade_in) * (pi / 2))
            if clip.fade_out:
                ramp *= np.sin(np.minimum(1, (clip.length - 1 - indices) / clip.fade_out) * (pi / 2))
            samples = samples * ramp[:, None]
        elif self.gain != 1:
            samples = samples * self.gain
        destination[left - frame:right - frame] += samples


def synth(indexes, note, rate, instrument):
    frequency = 440 * 2 ** ((note.key - 69) / 12)
    time = indexes / rate
    phase = 2 * pi * frequency * time
    attack = np.minimum(1, 250 * time)
    release = np.clip(1 - (indexes - note.length) * 20 / rate, 0, 1)
    if instrument == 'keys':
        wave = (np.sin(phase) + 0.25 * np.sin(phase * 2) * np.exp(-7 * time)) * np.exp(-2 * time)
    elif instrument == 'saw':
        wave = np.sin(phase)
        for harmonic in range(2, min(12, int(rate / (2 * frequency))) + 1):
            wave += np.sin(harmonic * phase) / harmonic
        wave *= 0.65
    elif instrument == 'drums':
        if note.key < 37:
            wave = np.sin(2 * pi * (55 * time + 1.3 * (1 - np.exp(-40 * time)))) * np.exp(-11 * time)
        else:
            noise = ((indexes.astype(np.uint32) * 1664525 + 1013904223) ^ (indexes * 2654435761)) & 65535
            wave = (noise / 32768 - 1) * np.exp(-35 * time)
    else:
        wave = np.sin(phase)
    return wave * attack * release * (0.25 * note.velocity / 127)


def process_effects(rack, samples, rate):
    if not len(rack):
        return samples
    frames = len(samples)
    if frames <= 2:
        samples = np.pad(samples, ((0, 3 - frames), (0, 0)))
    processed = rack.process(np.ascontiguousarray(samples.T), rate, reset=False)
    if processed.shape != samples.T.shape:
        raise RuntimeError('效果器返回了不完整的立体声数据')
    return processed.T[:frames]


class TrackMixer:
    def __init__(self, track, pool, rate, previous=None):
        self.track = track
        if previous is not None and track.clips is previous.track.clips:
            self.clips = previous.clips
        else:
            mixers = (ClipMixer(clip, pool, rate) for clip in track.clips)
            self.clips = Intervals(mixers, lambda mix: mix.clip.start, lambda mix: mix.clip.end)
        if previous is not None and previous.track.effects == track.effects:
            self.rack = previous.rack
        else:
            self.rack = effects_rack(track.effects)
        self.gain_points = np.asarray(track.gain_points).reshape(-1, 2).T
        self.pan_points = np.asarray(track.pan_points).reshape(-1, 2).T
        self.pan_gains = np.array((cos((track.pan + 1) * pi / 4), sin((track.pan + 1) * pi / 4)))

    def mix(self, scratch, frame, rate, launch=None, live_clock=0):
        track = self.track
        lead = len(scratch)
        if launch is not None:
            start, mixer = launch
            lead = min(lead, max(0, start - live_clock))
            cursor = lead
            while cursor < len(scratch):
                position = (live_clock + cursor - start) % mixer.clip.length
                width = min(len(scratch) - cursor, mixer.clip.length - position)
                mixer.mix(scratch[cursor:cursor + width], position, 0, rate, track.instrument)
                cursor += width
        for mixer in self.clips.overlapping(frame, frame + lead):
            mixer.mix(scratch[:lead], frame, mixer.clip.start, rate, track.instrument)
        return self.process(scratch, frame, rate)

    def process(self, samples, frame, rate):
        track = self.track
        samples = process_effects(self.rack, samples, rate)
        if self.gain_points.size or self.pan_points.size:
            timeline = np.arange(frame, frame + len(samples))
            gain = amplitude(np.interp(timeline, *self.gain_points)) if self.gain_points.size else None
            pan = (np.interp(timeline, *self.pan_points) + 1) * (pi / 4) if self.pan_points.size else None
            if pan is not None:
                samples *= np.column_stack((np.cos(pan), np.sin(pan)))
            else:
                samples *= self.pan_gains
            samples *= gain[:, None] if gain is not None else amplitude(track.gain)
        else:
            samples *= self.pan_gains * amplitude(track.gain)
        return samples


@dataclass(frozen=True)
class MixBlock:
    samples: np.ndarray
    meters: dict


class Mixer:
    def __init__(self, project, pool, processing=None):
        self.pool = pool
        self.processing = processing
        self.project = None
        self.track_mixers = {}
        self.master_effects = ()
        self.master = pb.Pedalboard()
        self.launches = {}
        self.update(project)

    def update(self, project):
        if self.project is project:
            return
        previous = self.track_mixers
        self.track_mixers = {
            track.id: previous[track.id] if track.id in previous and previous[track.id].track is track
            else TrackMixer(track, self.pool, project.rate, previous.get(track.id))
            for track in project.tracks
        }
        self.project = project
        self.end = project.end
        self.solo = {track.id for track in project.tracks if track.solo}
        self.buses = tuple(track.id for track in project.tracks if track.kind == 'bus')
        if project.master_effects != self.master_effects:
            self.master = effects_rack(project.master_effects)
            self.master_effects = project.master_effects

    def update_launches(self, launches):
        for track in self.launches.keys() - launches.keys():
            del self.launches[track]
        for track, (start, clip) in launches.items():
            existing = self.launches.get(track)
            if existing is None or existing[0] != start or existing[1].clip is not clip:
                self.launches[track] = start, ClipMixer(clip, self.pool, self.project.rate)

    def reset(self):
        self.master.reset()
        for mixer in self.track_mixers.values():
            mixer.rack.reset()

    def render(self, frame, count, *, live_clock=0, playback=False, stem=None):
        rate = self.project.rate
        outputs = {name: np.zeros((count, 2), dtype=np.float32) for name in ('', *self.buses)}
        scratch = np.empty((count, 2), dtype=np.float32)
        meters = {}
        routed = set()
        for track in self.project.tracks:
            if track.kind == 'bus' or track.mute or (stem is not None and track.id != stem):
                continue
            if self.solo and not self.solo.intersection((track.id, track.output, track.send)):
                continue
            scratch.fill(0)
            mix = self.track_mixers[track.id].mix(scratch, frame, rate, self.launches.get(track.id), live_clock)
            meters[track.id] = float(np.max(np.abs(mix)))
            out = track.output if track.output in self.buses and stem is None else ''
            outputs[out] += mix
            routed.add(out)
            if track.send in self.buses and stem is None:
                outputs[track.send] += mix * amplitude(track.send_db)
                routed.add(track.send)
        master = outputs['']
        for bus in self.buses:
            mixer = self.track_mixers[bus]
            if stem is None and not mixer.track.mute and (not self.solo or bus in routed or bus in self.solo):
                mix = mixer.process(outputs[bus], frame, rate)
                meters[bus] = float(np.max(np.abs(mix)))
                master += mix
        if stem is None:
            master = process_effects(self.master, master, rate)
        gain = amplitude(self.project.master_gain) if stem is None else 1.0
        if self.processing is None:
            master *= gain
        elif playback:
            master = self.processing.master(master, gain).astype(np.float32)
        else:
            master = self.processing.fir(master, (gain,)).astype(np.float32)
        if playback and self.project.metronome:
            self._click(master, frame)
        meters[''] = float(np.max(np.abs(master)))
        return MixBlock(master, meters)

    def _click(self, out, frame):
        project = self.project
        pulse = project.rate // 50
        first = max(0, floor((frame - pulse) / project.beat))
        last = ceil((frame + len(out)) / project.beat)
        for beat in range(first, last):
            tick = round(beat * project.beat)
            start = max(frame, tick)
            end = min(frame + len(out), tick + pulse)
            if start < end:
                t = np.arange(start - tick, end - tick) / pulse
                cycles = 28 if beat % project.beats_per_bar == 0 else 18
                signal = 0.20 * np.sin(2 * pi * cycles * t) * (1 - t) ** 3
                out[start - frame:end - frame] += signal[:, None]
