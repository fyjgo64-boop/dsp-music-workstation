from dataclasses import asdict, dataclass, field, replace
import json
from pathlib import Path
import re
from shutil import copyfile
from tempfile import TemporaryDirectory
from uuid import uuid4

import numpy as np
import soundfile as sf


def identifier():
    return uuid4().hex


@dataclass(frozen=True)
class Note:
    start: int
    length: int
    key: int
    velocity: int = 90


@dataclass(frozen=True)
class Clip:
    name: str
    start: int
    length: int
    id: str = field(default_factory=identifier)
    asset: str = ''
    offset: int = 0
    notes: tuple[Note, ...] = ()
    gain: float = 0
    fade_in: int = 0
    fade_out: int = 0
    takes: tuple[str, ...] = ()

    @property
    def end(self):
        return self.start + self.length

    def trimmed(self, start, end, asset_length=None):
        offset = self.offset + start - self.start
        length = end - start
        if (start < 0 or offset < 0 or length <= 0 or
                (asset_length is not None and offset + length > asset_length)):
            return self
        return replace(self, start=start, offset=offset, length=length,
                       fade_in=min(length, self.fade_in), fade_out=min(length, self.fade_out))

    def split(self, frame):
        if not self.start < frame < self.end:
            raise ValueError('播放头应位于片段内部')
        left = replace(self.trimmed(self.start, frame), fade_out=0)
        right = replace(self.trimmed(frame, self.end), id=identifier(), fade_in=0)
        return left, right


@dataclass(frozen=True)
class Effect:
    kind: str
    controls: tuple[tuple[str, float], ...] = ()
    enabled: bool = True
    path: str = ''


@dataclass(frozen=True)
class Track:
    name: str
    kind: str = 'audio'
    id: str = field(default_factory=identifier)
    clips: tuple[Clip, ...] = ()
    gain: float = 0
    pan: float = 0
    mute: bool = False
    solo: bool = False
    armed: bool = False
    input_channel: int = 0
    stereo_input: bool = False
    monitor: bool = False
    instrument: str = 'keys'
    output: str = ''
    send: str = ''
    send_db: float = -18
    gain_points: tuple[tuple[int, float], ...] = ()
    pan_points: tuple[tuple[int, float], ...] = ()
    effects: tuple[Effect, ...] = ()

    def with_clips(self, clips):
        return replace(self, clips=tuple(sorted(clips, key=lambda clip: clip.start)))

    def replacing(self, clip_id, *clips):
        return self.with_clips([*(clip for clip in self.clips if clip.id != clip_id), *clips])


@dataclass(frozen=True)
class Project:
    title: str = '未命名工程'
    rate: int = 48000
    tempo: float = 120
    beats_per_bar: int = 4
    tracks: tuple[Track, ...] = ()
    loop: tuple[int, int] = (0, 192000)
    looping: bool = False
    metronome: bool = False
    master_gain: float = 0
    master_effects: tuple[Effect, ...] = ()
    markers: tuple[tuple[int, str], ...] = ()

    @property
    def beat(self):
        return self.rate * 60 / self.tempo

    @property
    def end(self):
        return max((clip.end for track in self.tracks for clip in track.clips), default=0)

    @property
    def assets(self):
        return {asset for track in self.tracks for clip in track.clips
                for asset in (clip.asset, *clip.takes) if asset}

    def replacing(self, track):
        return replace(self, tracks=tuple(track if item.id == track.id else item for item in self.tracks))

    def removing(self, track_id):
        tracks = (replace(track, output='' if track.output == track_id else track.output,
                          send='' if track.send == track_id else track.send)
                  for track in self.tracks if track.id != track_id)
        return replace(self, tracks=tuple(tracks))


class History:
    def __init__(self, project):
        self.project = project
        self.past, self.future = [], []

    def submit(self, project):
        if project != self.project:
            self.past.append(self.project)
            del self.past[:-96]
            self.future.clear()
            self.project = project
        return self.project

    def undo(self):
        if self.past:
            self.future.append(self.project)
            self.project = self.past.pop()
        return self.project

    def redo(self):
        if self.future:
            self.past.append(self.project)
            self.project = self.future.pop()
        return self.project


class MediaPool:
    def __init__(self):
        self.directory = TemporaryDirectory(prefix='dsp-studio-')
        self.root = Path(self.directory.name)
        self.assets = {}
        self.peaks = {}

    @staticmethod
    def _filename(asset):
        if not re.fullmatch('[0-9a-f]{32}', asset):
            raise ValueError('媒体编号格式无效')
        return f'{asset}.f32'

    def register(self, path, asset):
        path = Path(path)
        size = path.stat().st_size
        if size == 0 or size % 8:
            raise ValueError(f'媒体数据长度不完整 {path.name}')
        self.assets[asset] = np.memmap(path, dtype='<f4', mode='r', shape=(size // 8, 2))
        return asset

    def import_audio(self, path, rate):
        import soxr

        asset = identifier()
        outfile = self.root / self._filename(asset)
        with sf.SoundFile(path) as source, outfile.open('wb') as sink:
            if source.channels > 2:
                raise ValueError('请导入单声道或双声道素材')
            resample = (soxr.ResampleStream(source.samplerate, rate, source.channels, dtype='float32',
                                            quality='HQ') if source.samplerate != rate else None)
            while source.tell() < source.frames:
                block = source.read(65536, dtype='float32', always_2d=True)
                if resample is not None:
                    block = resample.resample_chunk(block, last=source.tell() == source.frames)
                if source.channels == 1:
                    block = np.repeat(block, 2, axis=1)
                sink.write(np.asarray(block, dtype='<f4').tobytes())
        return self.register(outfile, asset)

    def add_samples(self, samples):
        asset = identifier()
        path = self.root / self._filename(asset)
        np.ascontiguousarray(samples, dtype='<f4').tofile(path)
        return self.register(path, asset)

    def preview(self, asset):
        cached = self.peaks.get(asset)
        if cached is None:
            samples = self.assets[asset]
            width = max(1, (len(samples) + 2047) // 2048)
            edges = np.arange(0, len(samples), width)
            # Prepare large media in import/open jobs so timeline paint never
            # scans a whole file. Reduce channels into one peak envelope.
            low = np.minimum.reduceat(samples, edges, axis=0).min(axis=1)
            high = np.maximum.reduceat(samples, edges, axis=0).max(axis=1)
            cached = self.peaks[asset] = (width, low, high)
        return cached

    def close(self):
        self.peaks.clear()
        self.assets.clear()
        self.directory.cleanup()


def media_directory(path):
    return path.with_suffix('.media')


def save_project(path, project, pool):
    path = Path(path)
    media = media_directory(path)
    media.mkdir(parents=True, exist_ok=True)
    for asset in project.assets:
        target = media / pool._filename(asset)
        if not target.exists():
            staged = target.with_suffix(f'.{identifier()}.tmp')
            try:
                copyfile(pool.assets[asset].filename, staged)
                staged.replace(target)
            finally:
                staged.unlink(missing_ok=True)
    staged = path.with_suffix(f'.{identifier()}.tmp')
    try:
        staged.write_text(json.dumps({'version': 1, 'project': asdict(project)}, ensure_ascii=False,
                                     allow_nan=False, indent=2) + '\n', encoding='utf-8')
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def load_project(path):
    def effects(values):
        return tuple(Effect(**(value | {'controls': tuple(map(tuple, value.get('controls', ())))}))
                     for value in values)

    path = Path(path)
    data = json.loads(path.read_text(encoding='utf-8'))
    if data.get('version') != 1:
        raise ValueError('工程文件版本不受支持')
    fields = data['project']
    tracks = []
    for record in fields.pop('tracks'):
        clips = []
        for row in record.pop('clips'):
            row['notes'] = tuple(Note(**note) for note in row.get('notes', ()))
            row['takes'] = tuple(row.get('takes', ()))
            clips.append(Clip(**row))
        record['effects'] = effects(record.get('effects', ()))
        for key in ('gain_points', 'pan_points'):
            record[key] = tuple(sorted(map(tuple, record.get(key, ()))))
        tracks.append(Track(**record).with_clips(clips))
    fields['master_effects'] = effects(fields.get('master_effects', ()))
    fields['markers'] = tuple(map(tuple, fields.get('markers', ())))
    fields['loop'] = tuple(fields['loop'])
    project = Project(tracks=tuple(tracks), **fields)
    if (project.rate not in (44100, 48000, 96000) or not 20 <= project.tempo <= 300 or
            not 1 <= project.beats_per_bar <= 12 or not 0 <= project.loop[0] < project.loop[1]):
        raise ValueError('工程采样时钟、拍号或循环范围无效')
    pool = MediaPool()
    try:
        for asset in project.assets:
            pool.register(media_directory(path) / pool._filename(asset), asset)
            pool.preview(asset)
        for track in project.tracks:
            if track.kind not in ('audio', 'midi', 'bus'):
                raise ValueError('工程包含未知轨道类型')
            for clip in track.clips:
                if clip.start < 0 or clip.offset < 0 or clip.length <= 0:
                    raise ValueError('工程包含超出范围的片段')
                if clip.asset and clip.offset + clip.length > len(pool.assets[clip.asset]):
                    raise ValueError(f'片段超出媒体长度 {clip.name}')
    except Exception:
        pool.close()
        raise
    return project, pool


def midi_clips(path, rate):
    import mido

    midi = mido.MidiFile(path)
    positions = {}
    notes = {}
    elapsed = 0.0
    tempo = 500000
    for event in mido.merge_tracks(midi.tracks):
        elapsed += mido.tick2second(event.time, midi.ticks_per_beat, tempo)
        if event.type == 'set_tempo':
            tempo = event.tempo
        elif event.type in ('note_on', 'note_off'):
            key = (event.channel, event.note)
            frame = round(elapsed * rate)
            if event.type == 'note_on' and event.velocity:
                positions.setdefault(key, []).append((frame, event.velocity))
            elif positions.get(key):
                start, velocity = positions[key].pop(0)
                notes.setdefault(event.channel, []).append(Note(start, max(1, frame - start), event.note, velocity))
    return {channel: tuple(sorted(items, key=lambda note: note.start)) for channel, items in notes.items()}


def write_midi(path, project):
    import mido

    midi = mido.MidiFile(ticks_per_beat=960)
    tempo = mido.bpm2tempo(project.tempo)
    header = midi.add_track('Tempo')
    header.append(mido.MetaMessage('set_tempo', tempo=tempo))
    header.append(mido.MetaMessage('time_signature', numerator=project.beats_per_bar, denominator=4))
    for channel, track in enumerate(item for item in project.tracks if item.kind == 'midi'):
        events = []
        for clip in track.clips:
            for note in clip.notes:
                start = max(0, note.start - clip.offset)
                end = min(clip.length, note.start + note.length - clip.offset)
                if end > start:
                    events.extend(((clip.start + start, 1, note.key, note.velocity),
                                   (clip.start + end, 0, note.key, 0)))
        out = midi.add_track(track.name.encode('latin1', errors='replace').decode('latin1'))
        previous = 0
        for frame, on, note, velocity in sorted(events):
            tick = round(frame / project.beat * midi.ticks_per_beat)
            out.append(mido.Message('note_on' if on else 'note_off', note=note,
                                    velocity=velocity, channel=channel % 16, time=tick - previous))
            previous = tick
    midi.save(path)
