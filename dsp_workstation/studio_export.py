from dataclasses import replace
import json
from pathlib import Path
import re
from shutil import which
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
import pedalboard as pb
import soundfile as sf

from .studio_mix import Mixer
from .studio_model import identifier


def stretch_clip(pool, clip, rate, speed, semitones):
    data = pool.assets[clip.asset][clip.offset:clip.offset + clip.length]
    audio = pb.time_stretch(np.ascontiguousarray(data.T), rate, stretch_factor=speed,
                            pitch_shift_in_semitones=semitones)
    asset = pool.add_samples(audio.T)
    pool.preview(asset)
    length = len(pool.assets[asset])
    return replace(clip, asset=asset, offset=0, length=length, takes=(),
                   fade_in=min(length, round(clip.fade_in / speed)),
                   fade_out=min(length, round(clip.fade_out / speed)))


def export_audio(path, project, pool, *, subtype='PCM_24', bounds=None, stem=None, lufs=None, processing=None):
    path = Path(path)
    output_format = 'FLAC' if path.suffix.lower() == '.flac' else 'WAV'
    if output_format == 'FLAC':
        subtype = 'PCM_24'
    with TemporaryDirectory(prefix='dsp-bounce-') as directory:
        raw_path = Path(directory) / 'mix.wav'
        begin, end = bounds or (0, project.end + project.rate)
        if end <= begin:
            raise ValueError('导出范围为空')
        mixer = Mixer(project, pool, processing)
        peak = 0.0
        with sf.SoundFile(raw_path, 'w', project.rate, 2, subtype='FLOAT') as output:
            for cursor in range(0, end, 4096):
                rendered = mixer.render(cursor, min(4096, end - cursor), stem=stem).samples
                rendered = rendered[max(0, begin - cursor):]
                if rendered.size:
                    if not np.isfinite(rendered).all():
                        raise ValueError('混音产生了无效样本，请检查效果链')
                    peak = max(peak, float(np.max(np.abs(rendered))))
                    output.write(rendered)

        staged = path.with_name(f'.{path.stem}.{identifier()}{path.suffix}')
        metadata = {}
        try:
            if lufs is not None and peak > 0:
                metadata = _master(raw_path, staged, project.rate, lufs, output_format, subtype)
            else:
                with sf.SoundFile(raw_path) as source, sf.SoundFile(staged, 'w', project.rate, 2,
                                                                    format=output_format, subtype=subtype) as target:
                    rng = np.random.default_rng(0)
                    for block in source.blocks(blocksize=65536, dtype='float32'):
                        if subtype != 'FLOAT':
                            # Add triangular dither at the destination quantizer's LSB.
                            block = block.astype(np.float64)
                            block += (rng.random(block.shape) - rng.random(block.shape)) / (2 ** 23)
                        target.write(block)
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)
    return {'frames': end - begin, 'peak': peak, **metadata}


def _master(source, target, rate, target_lufs, format_name, subtype):
    ffmpeg = which('ffmpeg')
    if not ffmpeg:
        raise RuntimeError('LUFS 母带导出需要 PATH 中的 FFmpeg')
    config = f'loudnorm=I={float(target_lufs):g}:TP=-1.0:LRA=11:print_format=json'
    base = [ffmpeg, '-hide_banner', '-nostdin', '-i', str(source)]
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

    def analyze(args):
        process = subprocess.run(base + args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                 encoding='utf-8', errors='replace', creationflags=flags, timeout=600)
        if process.returncode:
            raise RuntimeError(process.stderr[-1200:])
        matches = re.findall(r'\{\s*"input_i".*?\}', process.stderr, flags=re.S)
        if not matches:
            raise RuntimeError('FFmpeg 未返回响度测量')
        return json.loads(matches[-1])

    measured = analyze(['-af', config, '-f', 'null', '-'])
    if not np.isfinite(float(measured['input_i'])):
        raise ValueError('片段未达到 LUFS 有效测量门限')
    for key in ('I', 'TP', 'LRA', 'thresh'):
        config += f':measured_{key}={float(measured[f"input_{key.lower()}"]):g}'
    config += f':offset={float(measured["target_offset"]):g}:linear=true'
    codec = ('flac' if format_name == 'FLAC' else 'pcm_f32le' if subtype == 'FLOAT' else 'pcm_s24le')
    codec_options = ['-c:a', codec]
    if format_name == 'FLAC':
        codec_options += ['-sample_fmt', 's32', '-bits_per_raw_sample', '24']
    stats = analyze(['-af', config, '-ar', str(rate), *codec_options, str(target)])
    return {'lufs': float(stats['output_i']), 'true_peak': float(stats['output_tp'])}


def export_stems(directory, project, pool, bounds=None, *, processing=None):
    directory = Path(directory)
    results = []
    # Preserve the shared timeline and keep the master render distinct from stems.
    project = replace(project, tracks=tuple(replace(track, solo=False) for track in project.tracks))
    for index, track in enumerate(project.tracks, start=1):
        if track.kind != 'bus' and not track.mute and track.clips:
            name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', track.name).strip(' .') or 'Track'
            path = directory / f'{index:02d} {name}.wav'
            export_audio(path, project, pool, bounds=bounds, stem=track.id, processing=processing)
            results.append(path)
    return results
