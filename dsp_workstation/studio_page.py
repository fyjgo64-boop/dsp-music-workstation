from dataclasses import replace
from datetime import datetime
from pathlib import Path

import numpy as np
from PySide6.QtCore import QStandardPaths, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QInputDialog, QLabel, QListWidget, QMenu, QMessageBox, QProgressBar, QScrollArea,
    QSlider, QTabWidget, QVBoxLayout, QWidget,
)

from .audio import formula_audio
from .formula import EXAMPLE
from .formula_dialog import FormulaDialog
from .motion import MotionButton
from .sound_io import AudioDeviceError, audio_operation
from .studio_editors import EffectEditor, PianoEditor, buttons
from .studio_export import export_audio, export_stems, stretch_clip
from .studio_midi import MidiInput, MidiTake, midi_inputs
from .studio_mix import INSTRUMENTS, amplitude
from .studio_model import (
    Clip, Effect, History, MediaPool, Note, Project, Track, identifier, load_project,
    midi_clips, save_project, write_midi,
)
from .studio_timeline import TRACK_COLORS, Timeline
from .studio_transport import StudioTransport
from .ui import BLUE, CYAN, JobRunner, chart, curve, decimal, integer, page_layout, panel, status_label, toolbar


AUDIO_FILES = '音频和 MIDI (*.wav *.flac *.aiff *.aif *.ogg *.mp3 *.mid *.midi);;全部文件 (*)'
PROJECT_FILES = 'DSP 工程 (*.dspproj)'


def demo_project(pool):
    beat = 24000
    bar = 4 * beat
    tracks = []
    shapes = (
        ('鼓组', 'drums', -3, ((0, 36, 0.5, 114), (1, 38, 0.4, 85), (2, 36, 0.5, 104),
                            (3, 38, 0.4, 87), (0.5, 42, 0.2, 63), (2.5, 42, 0.2, 71))),
        ('贝斯', 'saw', -6, ((0, 36, 0.82, 102), (1.5, 36, 0.4, 83),
                          (2, 43, 0.8, 90), (3, 39, 0.7, 85))),
        ('和弦', 'keys', -8, ((0, 60, 2.7, 85), (0, 63, 2.7, 80), (0, 67, 2.7, 82), (0, 70, 2.7, 74))),
        ('主旋律', 'keys', -6, ((0.5, 72, 0.4, 100), (1, 75, 0.55, 91), (2.25, 79, 0.5, 89), (3, 77, 0.7, 82))),
    )
    bus = Track('空间回送', 'bus', gain=-7,
                effects=(Effect('Reverb', (('wet_level', 1.0), ('dry_level', 0.0))),))
    for name, instrument, gain, pattern in shapes:
        clips = []
        for segment, transpose in enumerate((0, -5, 3, -2)):
            shift = 0 if instrument == 'drums' else transpose
            notes = tuple(Note(round(start * beat), round(length * beat), key + shift, velocity)
                          for start, key, length, velocity in pattern)
            clips.append(Clip(name, segment * bar, bar, notes=notes))
        tracks.append(Track(name, 'midi', gain=gain, instrument=instrument, clips=tuple(clips),
                            send=bus.id if name in ('和弦', '主旋律') else ''))
    time = np.arange(2 * bar, dtype=np.float32) / 48000
    envelope = np.sin(np.pi * time / time[-1]) ** 2 * 0.10
    samples = np.column_stack((np.sin(2 * np.pi * 130.81 * time), np.sin(2 * np.pi * 196.0 * time)))
    asset = pool.add_samples(samples * envelope[:, None])
    pool.preview(asset)
    ambience = Track('音频采样', clips=(Clip('泛音铺底', 0, 2 * bar, asset=asset),
                                     Clip('泛音铺底', 2 * bar, 2 * bar, asset=asset)))
    return Project('晨间节拍', tracks=(*tracks, ambience, bus), loop=(0, 4 * bar),
                   markers=((0, '起始'), (2 * bar, '变奏')))


class ChannelStrip(QFrame):
    def __init__(self, name, color, edit, flags, effects, parent=None):
        super().__init__(parent)
        self.setObjectName('surface')
        self.setFixedWidth(121)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 7, 8, 7)
        layout.setSpacing(5)
        self.name = QLabel(name)
        self.name.setObjectName('trackName')
        self.name.setMinimumWidth(0)
        self.name.setStyleSheet(f'color: {color};')
        layout.addWidget(self.name)
        self.pair = QHBoxLayout()
        layout.addLayout(self.pair)
        self.peak = QProgressBar()
        self.peak.setObjectName('studioMeter')
        self.peak.setOrientation(Qt.Orientation.Vertical)
        self.peak.setRange(0, 60)
        self.peak.setTextVisible(False)
        self.peak.setFixedWidth(8)
        self.peak.setAccessibleName('峰值电平')
        self.fader = QSlider(Qt.Orientation.Vertical)
        self.fader.setRange(-600, 120)
        self.fader.setFixedHeight(75)
        self.fader.setAccessibleName(f'{name} 音量')
        self.fader.valueChanged.connect(lambda value: edit(value / 10, not self.fader.isSliderDown()))
        self.fader.sliderReleased.connect(lambda: edit(self.fader.value() / 10, True))
        self.pair.addWidget(self.peak)
        self.pair.addWidget(self.fader)
        self.value = status_label('0.0 dB')
        self.pair.addWidget(self.value, stretch=1)
        self.fader.valueChanged.connect(lambda value: self.value.setText(f'{value / 10:+.1f} dB'))
        row = QHBoxLayout()
        self.toggles = {}
        for flag, label in flags:
            widget = MotionButton(label)
            widget.setCheckable(True)
            widget.setFixedWidth(30)
            widget.toggled.connect(lambda active, flag=flag: edit(active, True, flag))
            self.toggles[flag] = widget
            row.addWidget(widget)
        if flags:
            layout.addLayout(row)
        self.fx = MotionButton('插入效果')
        self.fx.clicked.connect(effects)
        layout.addWidget(self.fx)

    def update_strip(self, name, gain, effects, track=None):
        self.name.setText(self.name.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 102))
        self.name.setToolTip(name)
        if not self.fader.isSliderDown():
            self.fader.blockSignals(True)
            self.fader.setValue(round(10 * gain))
            self.fader.blockSignals(False)
            self.value.setText(f'{gain:+.1f} dB')
        self.fx.setText(f'插入 · {len(effects)}' if effects else '插入效果')
        for flag, button in self.toggles.items():
            button.blockSignals(True)
            button.setChecked(getattr(track, flag))
            button.blockSignals(False)

    def level(self, value):
        db = 20 * np.log10(max(value, 0.001))
        self.peak.setValue(max(0, min(60, round(db + 60))))


class StudioPage(QWidget):
    def __init__(self, processing=lambda: None):
        super().__init__()
        self.processing = processing
        self.pool = MediaPool()
        self.history = History(demo_project(self.pool))
        self.saved = self.project
        self.path = None
        self.selected_track = self.project.tracks[0].id
        self.selected_clip = ''
        self.clipboard = None
        self.source_signature = None
        self.transport = StudioTransport()
        self.formula_text = EXAMPLE
        self.master_sequence = None
        self.midi = None
        self.midi_capture = {}
        self.punch = False
        self.devices = (None, None)
        self.follow = True
        self.strips = {}
        self.jobs = JobRunner(self)
        self.jobs.succeeded.connect(self._success)
        self.jobs.failed.connect(self._error)
        self.on_complete = None
        self.autosave_path = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)) / 'AutoSave.dspproj'
        self.autosaved = self.project
        self.timer = QTimer(self, interval=33)
        self.timer.timeout.connect(self._tick)
        self.auto_timer = QTimer(self, interval=60000)
        self.auto_timer.timeout.connect(self._autosave)
        self.auto_timer.start()
        self._build()
        self._redraw()

    @property
    def project(self):
        return self.history.project

    def _build(self):
        layout = page_layout(self, '音乐工作室', '编曲、录音与混音')
        commands, tools = toolbar()
        layout.addWidget(commands)
        self._menu(tools, '工程', (('新工程', self._new), ('打开…', self._open), ('保存', self._save),
                                   ('另存为…', lambda: self._save(True)), ('恢复自动保存…', lambda: self._open(self.autosave_path)),
                                   ('导入音频 / MIDI…', self._import_dialog), ('导出 MIDI…', self._midi_export),
                                   ('导出混音…', self._export_dialog), ('导出分轨…', self._stems),
                                   ('音频与 MIDI 设备…', self._device_dialog)))
        self._menu(tools, '轨道', (('添加音频轨', lambda: self._add_track('audio')), ('添加乐器轨', lambda: self._add_track('midi')),
                                   ('添加总线', lambda: self._add_track('bus')), ('添加空白 MIDI 片段', self._new_midi),
                                   ('插入 XeLaTeX 波形…', self._insert_formula),
                                   ('轨道设置…', self._track_dialog), ('移除所选轨道', self._remove_track)))
        self._menu(tools, '编辑', (('撤销', self._undo), ('重做', self._redo), ('分割片段', self._split),
                                   ('复制片段', self._copy), ('粘贴片段', self._paste), ('重复片段', self._duplicate),
                                   ('删除片段', self._delete), ('自动交叉淡化', self._crossfade),
                                   ('片段属性…', self._clip_dialog), ('钢琴卷帘…', self._piano),
                                   ('变速 / 移调…', self._stretch), ('在播放头添加标记…', self._mark),
                                   ('在播放头写入自动化…', self._automation_dialog)))
        self.title = status_label()
        self.title.setObjectName('sectionTitle')
        tools.addWidget(self.title, stretch=1)
        self.tempo = decimal(20, 300, 120, digits=1, suffix=' BPM')
        self.tempo.setKeyboardTracking(False)
        self.tempo.valueChanged.connect(self._tempo)
        tools.addWidget(self.tempo)

        transport, controls = toolbar()
        layout.addWidget(transport)
        self.play = MotionButton('播放', primary=True)
        self.play.clicked.connect(self._play_pause)
        self.stop_button = MotionButton('■ 停止')
        self.stop_button.clicked.connect(self._stop)
        self.record = MotionButton('● 录音')
        self.record.clicked.connect(self._record)
        self.looping = MotionButton('循环')
        self.looping.setCheckable(True)
        self.looping.setToolTip('按住 Shift 拖动时间标尺可定义循环区间')
        self.looping.toggled.connect(lambda value: self._submit(replace(self.project, looping=value)))
        self.click = MotionButton('节拍器')
        self.click.setCheckable(True)
        self.click.toggled.connect(lambda value: self._submit(replace(self.project, metronome=value)))
        self.position = status_label('001.1 · 00:00.000')
        self.position.setObjectName('number')
        for widget in (self.play, self.stop_button, self.record, self.looping, self.click, self.position):
            controls.addWidget(widget)
        controls.addStretch()
        snap = QCheckBox('吸附')
        snap.setChecked(True)
        snap.toggled.connect(lambda checked: setattr(self.timeline, 'snap', checked))
        follow = QCheckBox('跟随')
        follow.setChecked(True)
        follow.toggled.connect(lambda checked: setattr(self, 'follow', checked))
        controls.addWidget(snap)
        controls.addWidget(follow)

        row = QHBoxLayout()
        row.setSpacing(10)
        layout.addLayout(row, stretch=3)
        self.timeline = Timeline()
        self.timeline.setObjectName('studioTimeline')
        self.timeline.selected.connect(self._select)
        self.timeline.seek.connect(self._seek)
        self.timeline.move_clip.connect(self._move)
        self.timeline.note_editor.connect(self._piano)
        self.timeline.loop_region.connect(self._loop_region)
        self.timeline.dropped.connect(self._import)
        row.addWidget(self.timeline, stretch=1)
        card, inspector = panel('检查器')
        card.setFixedWidth(202)
        row.addWidget(card)
        self.inspect_track = QLabel()
        self.inspect_track.setObjectName('trackName')
        self.inspect_track.setWordWrap(True)
        self.inspect_clip = status_label()
        inspector.addWidget(self.inspect_track)
        inspector.addWidget(self.inspect_clip)
        self.track_settings = MotionButton('轨道设置')
        self.track_settings.clicked.connect(self._track_dialog)
        self.clip_settings = MotionButton('片段属性')
        self.clip_settings.clicked.connect(self._clip_dialog)
        self.piano_button = MotionButton('钢琴卷帘')
        self.piano_button.clicked.connect(self._piano)
        self.automate = MotionButton('自动化节点')
        self.automate.clicked.connect(self._automation_dialog)
        for widget in (self.track_settings, self.clip_settings, self.piano_button, self.automate):
            inspector.addWidget(widget)
        inspector.addStretch()

        self.tabs = QTabWidget()
        self.tabs.setMinimumHeight(214)
        layout.addWidget(self.tabs, stretch=2)
        self.mixer_scroll = QScrollArea()
        self.mixer_scroll.setWidgetResizable(True)
        self.mixer_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.tabs.addTab(self.mixer_scroll, '调音台')
        live = QWidget()
        column = QVBoxLayout(live)
        queue_bar = QHBoxLayout()
        self.launch_button = MotionButton('下小节触发', primary=True)
        self.launch_button.clicked.connect(self._launch_selected)
        arrangement = MotionButton('返回编曲')
        arrangement.clicked.connect(self.transport.return_to_arrangement)
        queue_bar.addWidget(self.launch_button)
        queue_bar.addWidget(arrangement)
        queue_bar.addStretch()
        column.addLayout(queue_bar)
        self.launch_clips = QListWidget()
        self.launch_clips.itemDoubleClicked.connect(lambda _: self._launch_selected())
        column.addWidget(self.launch_clips)
        self.tabs.addTab(live, '片段触发')
        library = QWidget()
        media_layout = QVBoxLayout(library)
        actions = QHBoxLayout()
        import_button = MotionButton('导入素材')
        import_button.clicked.connect(self._import_dialog)
        insert_button = MotionButton('插入到播放头')
        insert_button.clicked.connect(self._insert_media)
        actions.addWidget(import_button)
        actions.addWidget(insert_button)
        actions.addStretch()
        media_layout.addLayout(actions)
        self.media_list = QListWidget()
        self.media_list.itemDoubleClicked.connect(lambda _: self._insert_media())
        media_layout.addWidget(self.media_list)
        self.tabs.addTab(library, '媒体库')
        self.master_plot = chart('主输出实时波形', '时间', 's', '幅度', legend=True)
        self.master_plot.setYRange(-1.05, 1.05, padding=0)
        self.master_left = curve(self.master_plot, BLUE, '左声道', live=True)
        self.master_right = curve(self.master_plot, CYAN, '右声道', live=True)
        self.master_tab = self.tabs.addTab(self.master_plot, '主输出波形')
        self.tabs.currentChanged.connect(self._show_master_wave)

        self.message = status_label('空格播放 · Ctrl+滚轮缩放 · Shift+拖动标尺设置循环区间')
        layout.addWidget(self.message)
        shortcuts = (
            ('Space', self._play_pause), ('Home', lambda: self._seek(0)), ('Ctrl+N', self._new),
            ('Ctrl+O', self._open), ('Ctrl+S', self._save), ('Ctrl+Z', self._undo), ('Ctrl+Y', self._redo),
            ('Ctrl+Shift+Z', self._redo), ('Ctrl+I', self._import_dialog), ('Ctrl+E', self._split),
            ('Ctrl+C', self._copy), ('Ctrl+V', self._paste), ('Ctrl+D', self._duplicate), ('Delete', self._delete),
        )
        for key, handler in shortcuts:
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(handler)

    def _menu(self, layout, label, actions):
        widget = MotionButton(label)
        menu = QMenu(widget)
        for title, handler in actions:
            menu.addAction(title).triggered.connect(lambda _, run=handler: run())
        widget.setMenu(menu)
        layout.addWidget(widget)

    def _submit(self, project):
        self.history.submit(project)
        self.transport.project = project
        self._redraw()

    def _select(self, track, clip):
        self.selected_track, self.selected_clip = track, clip
        self._selection()

    def _selected(self):
        track = next((item for item in self.project.tracks if item.id == self.selected_track), None)
        clip = next((item for item in track.clips if item.id == self.selected_clip), None) if track else None
        return track, clip

    def _selection(self):
        track, clip = self._selected()
        self.timeline.show_project(self.project, self.pool, (self.selected_track, self.selected_clip))
        self.inspect_track.setText(track.name if track else '选择轨道')
        self.inspect_clip.setText(f'{clip.name}\n{clip.start / self.project.rate:.3f} s · '
                                  f'{clip.length / self.project.rate:.3f} s' if clip else '')
        self.track_settings.setEnabled(track is not None)
        self.automate.setEnabled(track is not None)
        self.clip_settings.setEnabled(clip is not None)
        self.piano_button.setEnabled(bool(track and track.kind == 'midi' and clip))

    def _redraw(self):
        project = self.project
        self.title.setText(project.title + (' ●' if project != self.saved else ''))
        self.tempo.blockSignals(True)
        self.tempo.setValue(project.tempo)
        self.tempo.blockSignals(False)
        for widget, value in ((self.looping, project.looping), (self.click, project.metronome)):
            widget.blockSignals(True)
            widget.setChecked(value)
            widget.blockSignals(False)
        self._selection()
        self._mixer()
        self._sources()
        self._position()

    def _mixer(self):
        project = self.project
        if tuple(self.strips) != ('', *(track.id for track in project.tracks)):
            mixer = QWidget()
            strips = QHBoxLayout(mixer)
            strips.setContentsMargins(6, 7, 6, 7)
            strips.setAlignment(Qt.AlignmentFlag.AlignLeft)
            master = ChannelStrip('主输出', '#2858da', self._master_gain, (), lambda: self._effects(''))
            self.strips = {'': master}
            strips.addWidget(master)
            for i, track in enumerate(project.tracks):
                flags = [('mute', 'M'), ('solo', 'S')]
                if track.kind != 'bus':
                    flags.append(('armed', 'R'))
                column = ChannelStrip(track.name, TRACK_COLORS[i % len(TRACK_COLORS)],
                                      lambda value, commit, flag='gain', track_id=track.id: self._mix_control(track_id, flag, value, commit),
                                      flags, lambda track_id=track.id: self._effects(track_id))
                strips.addWidget(column)
                self.strips[track.id] = column
            self.mixer_scroll.setWidget(mixer)
        self.strips[''].update_strip('主输出', project.master_gain, project.master_effects)
        for track in project.tracks:
            self.strips[track.id].update_strip(track.name, track.gain, track.effects, track)

    def _sources(self):
        items = [(track.id, clip) for track in self.project.tracks for clip in track.clips]
        tracks = {track.id: track for track in self.project.tracks}
        signature = tuple((tracks[track].name, clip.id, clip.name, clip.start, clip.asset) for track, clip in items)
        self.launch_rows = items
        if self.source_signature == signature:
            return
        self.source_signature = signature
        self.launch_clips.clear()
        self.media_list.clear()
        self.media_rows = {}
        for track, clip in items:
            self.launch_clips.addItem(f'{tracks[track].name}  ·  {clip.name}  ·  {clip.start / self.project.rate:.2f} s')
            if clip.asset and clip.asset not in self.media_rows:
                self.media_rows[clip.asset] = clip.name
                self.media_list.addItem(f'{clip.name}  ·  {len(self.pool.assets[clip.asset]) / self.project.rate:.2f} s')

    def _mix_control(self, track_id, field, value, commit):
        track = next((item for item in self.project.tracks if item.id == track_id), None)
        if track is not None:
            project = self.project.replacing(replace(track, **{field: value}))
            self._submit(project) if commit else setattr(self.transport, 'project', project)

    def _master_gain(self, value, commit):
        project = replace(self.project, master_gain=value)
        self._submit(project) if commit else setattr(self.transport, 'project', project)

    def _effects(self, track_id):
        track = next((item for item in self.project.tracks if item.id == track_id), None)
        dialog = EffectEditor(track.effects if track else self.project.master_effects, self)
        if dialog.exec():
            effects = tuple(dialog.effects)
            project = self.project.replacing(replace(track, effects=effects)) if track else replace(self.project, master_effects=effects)
            self._submit(project)

    def _tempo(self, value):
        ratio = self.project.tempo / value

        def stretch(frame):
            return max(0, round(frame * ratio))

        def align(clip):
            notes = tuple(replace(note, start=stretch(note.start), length=max(1, stretch(note.length)))
                          for note in clip.notes)
            length = max(1, stretch(clip.length))
            return replace(clip, start=stretch(clip.start), offset=stretch(clip.offset), length=length, notes=notes,
                           fade_in=min(length, stretch(clip.fade_in)), fade_out=min(length, stretch(clip.fade_out)))

        tracks = tuple(track.with_clips(align(clip) for clip in track.clips) if track.kind == 'midi' else track
                       for track in self.project.tracks)
        self._submit(replace(self.project, tempo=value, tracks=tracks))

    def _add_track(self, kind):
        names = {'audio': '音频轨', 'midi': '乐器轨', 'bus': '总线'}
        count = sum(track.kind == kind for track in self.project.tracks)
        track = Track(f'{names[kind]} {count + 1}', kind)
        self.selected_track, self.selected_clip = track.id, ''
        self._submit(replace(self.project, tracks=(*self.project.tracks, track)))
        return track

    def _remove_track(self):
        track, _ = self._selected()
        if track is not None:
            self.selected_track = self.selected_clip = ''
            self._submit(self.project.removing(track.id))

    def _edit_selection(self, *clips):
        track, clip = self._selected()
        if track is not None and clip is not None:
            self.selected_clip = clips[-1].id if clips else ''
            self._submit(self.project.replacing(track.replacing(clip.id, *clips)))

    def _new_midi(self):
        track, _ = self._selected()
        if track is None or track.kind != 'midi':
            track = self._add_track('midi')
        clip = Clip('MIDI 片段', self.transport.position, round(self.project.beat * self.project.beats_per_bar))
        self.selected_clip = clip.id
        self._submit(self.project.replacing(track.with_clips((*track.clips, clip))))
        self._piano()

    def _move(self, source, destination, clip):
        tracks = {track.id: track for track in self.project.tracks}
        if source in tracks and destination in tracks:
            tracks[source] = tracks[source].replacing(clip.id)
            target = tracks[destination]
            tracks[destination] = target.with_clips((*target.clips, clip))
            self.selected_track, self.selected_clip = destination, clip.id
            self._submit(replace(self.project, tracks=tuple(tracks.values())))

    def _split(self):
        _, clip = self._selected()
        if clip is not None:
            try:
                self._edit_selection(*clip.split(self.transport.position))
            except ValueError as error:
                self.message.setText(str(error))

    def _copy(self):
        track, clip = self._selected()
        if clip is not None:
            self.clipboard = (track.kind, clip)

    def _paste(self):
        track, _ = self._selected()
        if self.clipboard and track and self.clipboard[0] == track.kind:
            clip = replace(self.clipboard[1], id=identifier(), start=self.transport.position)
            self.selected_clip = clip.id
            self._submit(self.project.replacing(track.with_clips((*track.clips, clip))))

    def _duplicate(self):
        _, clip = self._selected()
        if clip is not None:
            self._edit_selection(clip, replace(clip, id=identifier(), start=clip.end))

    def _delete(self):
        self._edit_selection()

    def _crossfade(self):
        track, clip = self._selected()
        if clip is None or track.kind != 'audio':
            return
        following = next((item for item in track.clips if clip.start < item.start < clip.end), None)
        if following is None:
            self.message.setText('选中较早的片段，与后一个音频片段重叠后即可交叉淡化。')
            return
        overlap = min(clip.end, following.end) - following.start
        clips = tuple(replace(item, fade_out=overlap) if item.id == clip.id else
                      replace(item, fade_in=overlap) if item.id == following.id else item for item in track.clips)
        self._submit(self.project.replacing(track.with_clips(clips)))

    def _track_dialog(self):
        track, _ = self._selected()
        if track is None:
            return
        dialog, form, layout = self._dialog('轨道设置')
        from PySide6.QtWidgets import QLineEdit
        name = QLineEdit(track.name)
        pan = decimal(-100, 100, track.pan * 100, suffix=' %')
        kind = QComboBox()
        for key, label in INSTRUMENTS.items():
            kind.addItem(label, key)
        kind.setCurrentIndex(kind.findData(track.instrument))
        form.addRow('名称', name)
        form.addRow('声像', pan)
        output, send = QComboBox(), QComboBox()
        output.addItem('主输出', '')
        send.addItem('关闭', '')
        if track.kind != 'bus':
            for bus in self.project.tracks:
                if bus.kind == 'bus':
                    output.addItem(bus.name, bus.id)
                    send.addItem(bus.name, bus.id)
            output.setCurrentIndex(max(0, output.findData(track.output)))
            send.setCurrentIndex(max(0, send.findData(track.send)))
        send_level = decimal(-60, 6, track.send_db, suffix=' dB')
        stereo = QCheckBox('立体声输入')
        stereo.setChecked(track.stereo_input)
        channel = integer(1, 128, track.input_channel + 1)
        monitor = QCheckBox('直接监听输入')
        monitor.setChecked(track.monitor)
        if track.kind != 'bus':
            form.addRow('输出路由', output)
            form.addRow('发送到', send)
            form.addRow('发送电平', send_level)
        if track.kind == 'midi':
            form.addRow('乐器', kind)
        elif track.kind == 'audio':
            form.addRow('输入起始通道', channel)
            form.addRow(stereo)
            form.addRow(monitor)
        buttons(dialog, layout)
        if dialog.exec():
            edited = replace(track, name=name.text().strip() or track.name, pan=pan.value() / 100,
                             output=output.currentData(), send=send.currentData(), send_db=send_level.value(),
                             instrument=kind.currentData(), input_channel=channel.value() - 1,
                             stereo_input=stereo.isChecked(), monitor=monitor.isChecked())
            self._submit(self.project.replacing(edited))

    def _clip_dialog(self):
        _, clip = self._selected()
        if clip is None:
            return
        from PySide6.QtWidgets import QLineEdit
        dialog, form, layout = self._dialog('片段属性')
        scale = self.project.rate / 1000
        name = QLineEdit(clip.name)
        start = decimal(0, 24 * 3600 * 1000, clip.start / scale, digits=2, suffix=' ms')
        offset = decimal(0, 24 * 3600 * 1000, clip.offset / scale, digits=2, suffix=' ms')
        length = decimal(0.02, 24 * 3600 * 1000, clip.length / scale, digits=2, suffix=' ms')
        gain = decimal(-60, 24, clip.gain, suffix=' dB')
        fade_in = decimal(0, clip.length / scale, clip.fade_in / scale, digits=2, suffix=' ms')
        fade_out = decimal(0, clip.length / scale, clip.fade_out / scale, digits=2, suffix=' ms')
        for label, widget in (('名称', name), ('时间线起点', start), ('源素材偏移', offset), ('长度', length),
                              ('增益', gain), ('淡入', fade_in), ('淡出', fade_out)):
            form.addRow(label, widget)
        takes = QComboBox()
        for i, asset in enumerate(clip.takes, start=1):
            takes.addItem(f'Take {i} · {len(self.pool.assets[asset]) / self.project.rate:.2f} s', asset)
        takes.setCurrentIndex(takes.findData(clip.asset))
        if clip.takes:
            form.addRow('录音 Take', takes)
        buttons(dialog, layout)
        if dialog.exec():
            position, width = round(offset.value() * scale), max(1, round(length.value() * scale))
            asset = takes.currentData() or clip.asset
            if asset:
                width = min(width, len(self.pool.assets[asset]) - position)
            if width <= 0:
                self.message.setText('所选区间超出素材范围。')
                return
            self._edit_selection(replace(clip, name=name.text().strip() or clip.name, start=round(start.value() * scale),
                                         offset=position, length=width, asset=asset, gain=gain.value(),
                                         fade_in=min(width, round(fade_in.value() * scale)),
                                         fade_out=min(width, round(fade_out.value() * scale))))

    def _piano(self):
        track, clip = self._selected()
        if track and track.kind == 'midi' and clip:
            dialog = PianoEditor(clip, self.project, self)
            if dialog.exec():
                self._edit_selection(replace(clip, notes=dialog.notes))

    def _stretch(self):
        track, clip = self._selected()
        if not clip or not clip.asset:
            return
        dialog, form, layout = self._dialog('音频变速 / 移调')
        speed = decimal(0.25, 4, 1, digits=2, suffix=' ×')
        pitch = decimal(-24, 24, 0, digits=2, suffix=' 半音')
        form.addRow('速度', speed)
        form.addRow('音高', pitch)
        buttons(dialog, layout)
        if dialog.exec():
            pool, rate, factor, shift = self.pool, self.project.rate, speed.value(), pitch.value()
            self._do(lambda: stretch_clip(pool, clip, rate, factor, shift),
                     lambda updated: self._move(track.id, track.id, updated), '正在渲染变速与移调…')

    def _automation_dialog(self):
        track, _ = self._selected()
        if track is None:
            return
        dialog, form, layout = self._dialog('轨道自动化')
        parameter = QComboBox()
        parameter.addItems(['音量 dB', '声像 %'])
        time = decimal(0, 3600 * 24, self.transport.position / self.project.rate, digits=3, suffix=' s')
        value = decimal(-100, 100, track.gain, digits=2)
        remove = QCheckBox('移除当前位置的节点')
        form.addRow('参数', parameter)
        form.addRow('时间', time)
        form.addRow('值', value)
        form.addRow(remove)
        buttons(dialog, layout)
        if dialog.exec():
            pan = parameter.currentIndex() == 1
            field = 'pan_points' if pan else 'gain_points'
            points = dict(getattr(track, field))
            frame = round(time.value() * self.project.rate)
            if remove.isChecked():
                points.pop(frame, None)
            else:
                points[frame] = value.value() / 100 if pan else min(12, max(-60, value.value()))
            self._submit(self.project.replacing(replace(track, **{field: tuple(sorted(points.items()))})))

    def _mark(self):
        name, ok = QInputDialog.getText(self, '标记', '标记名称')
        if ok and name.strip():
            markers = dict(self.project.markers)
            markers[self.transport.position] = name.strip()
            self._submit(replace(self.project, markers=tuple(sorted(markers.items()))))

    def _loop_region(self, start, end):
        self._submit(replace(self.project, loop=(start, end), looping=True))

    def _undo(self):
        self._submit(self.history.undo())

    def _redo(self):
        self._submit(self.history.redo())

    def _launch_selected(self):
        index = self.launch_clips.currentRow()
        if index < 0:
            return
        track_id, clip = self.launch_rows[index]
        track = next(item for item in self.project.tracks if item.id == track_id)
        if not self.transport.active:
            self._play_pause()
        if self.transport.active:
            self.transport.launch(track, clip)
            self.message.setText(f'已排队 · {clip.name} 将在下一个可调度的小节开始循环。')

    def _insert_media(self):
        row = self.media_list.currentRow()
        if row < 0:
            return
        track, _ = self._selected()
        if track is None or track.kind != 'audio':
            track = self._add_track('audio')
        asset = tuple(self.media_rows)[row]
        clip = Clip(self.media_rows[asset], self.transport.position, len(self.pool.assets[asset]), asset=asset)
        self.selected_clip = clip.id
        self._submit(self.project.replacing(track.with_clips((*track.clips, clip))))

    def _dialog(self, title):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setMinimumWidth(395)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        layout.addLayout(form)
        return dialog, form, layout

    def _device_dialog(self):
        dialog, form, layout = self._dialog('音频与 MIDI 设备')
        inputs, outputs = QComboBox(), QComboBox()
        inputs.addItem('系统默认', None)
        outputs.addItem('系统默认', None)
        devices, interfaces = (), ()
        try:
            with audio_operation() as sd:
                devices = sd.query_devices()
                interfaces = sd.query_hostapis()
        except AudioDeviceError as error:
            layout.addWidget(status_label(str(error)))
        for index, device in enumerate(devices):
            label = f'{device["name"]} · {interfaces[device["hostapi"]]["name"]}'
            if device['max_input_channels']:
                inputs.addItem(label, index)
            if device['max_output_channels'] >= 2:
                outputs.addItem(label, index)
        inputs.setCurrentIndex(max(0, inputs.findData(self.devices[0])))
        outputs.setCurrentIndex(max(0, outputs.findData(self.devices[1])))
        midi = QComboBox()
        midi.addItem('关闭硬件 MIDI', None)
        for index, label in midi_inputs():
            midi.addItem(label, index)
        punch = QCheckBox('录音仅写入循环区间')
        punch.setChecked(self.punch)
        meter = integer(1, 12, self.project.beats_per_bar)
        rate = QComboBox()
        for sampling in (44100, 48000, 96000):
            rate.addItem(f'{sampling} Hz', sampling)
        rate.setCurrentIndex(rate.findData(self.project.rate))
        rate.setEnabled(not any(track.clips for track in self.project.tracks))
        for name, widget in (('录音设备', inputs), ('监听设备', outputs), ('MIDI 键盘', midi),
                             ('每小节拍数', meter), ('工程采样率', rate)):
            form.addRow(name, widget)
        form.addRow(punch)
        buttons(dialog, layout)
        if dialog.exec():
            self._pause()
            self.devices = inputs.currentData(), outputs.currentData()
            self.punch = punch.isChecked()
            if self.midi:
                self.midi.close()
                self.midi = None
            if midi.currentData() is not None:
                try:
                    self.midi = MidiInput(midi.currentData())
                except OSError as error:
                    self.message.setText(str(error))
            self._submit(replace(self.project, rate=rate.currentData(), beats_per_bar=meter.value()))

    def _play_pause(self):
        if self.transport.active:
            self._pause()
        else:
            self._start(False)

    def _start(self, record):
        route = self.processing()
        if route is None:
            self._start_transport(record, None)
        else:
            self._do(lambda: route.master(np.zeros((16, 2)), amplitude(self.project.master_gain)),
                     lambda _: self._start_transport(record, route), '正在准备音频计算后端…')

    def _start_transport(self, record, route):
        try:
            self.transport.play(self.project, self.pool, device=self.devices, record=record,
                                punch=self.punch, processing=route)
        except (OSError, ValueError, AudioDeviceError) as error:
            self.message.setText(f'音频设备打开失败。{error}')
            return
        self.play.setText('暂停')
        self.record.setText('● 录制中' if record else '● 录音')
        self.timer.start()

    def _record(self):
        self._pause()
        armed = [track for track in self.project.tracks if track.kind != 'bus' and track.armed]
        if not armed:
            self.message.setText('先在调音台点亮需要录制的轨道 R。')
            return
        if any(track.kind == 'midi' for track in armed) and self.midi is None:
            self.message.setText('录制 MIDI 前请选择已连接的 MIDI 键盘。')
            if not any(track.kind == 'audio' for track in armed):
                return
        midi_tracks = [track for track in armed if track.kind == 'midi']
        self.midi_capture = {track.id: MidiTake() for track in midi_tracks} if self.midi else {}
        if self.midi:
            self.midi.queue.clear()
        self._start(True)

    def _tick(self):
        sound = self.transport
        self._read_midi()
        if sound.error or sound.ended:
            if sound.error:
                self.message.setText(f'混音引擎停止。{sound.error}')
            self._pause()
            return
        if not self.isVisible():
            return
        self.timeline.playhead(sound.position, follow=self.follow)
        self._position()
        if self.tabs.currentIndex() == 0:
            for track, strip in self.strips.items():
                strip.level(sound.meters.get(track, 0))
        elif self.tabs.currentIndex() == self.master_tab:
            self._show_master_wave()
        if sound.underruns:
            self.message.setText(f'声卡报告 {sound.underruns} 次缓冲欠载或输入溢出。')

    def _show_master_wave(self, *_):
        if self.tabs.currentIndex() != self.master_tab:
            return
        history = self.transport.output_history
        record = history, history.sequence, self.project.rate
        if record == self.master_sequence:
            return
        available = history.snapshot()
        if available is not None:
            if self.master_sequence is None or self.master_sequence[2] != self.project.rate:
                self.master_plot.setXRange(-1023 / self.project.rate, 0, padding=0)
            samples = available[-1024:]
            time = (np.arange(len(samples)) - len(samples) + 1) / self.project.rate
            self.master_left.setData(time, samples[:, 0])
            self.master_right.setData(time, samples[:, 1])
            self.master_sequence = record

    def _read_midi(self):
        if self.midi and self.midi_capture:
            while self.midi.queue:
                key, velocity, arrived = self.midi.queue.popleft()
                correction = round((arrived - self.transport.callback_time) * self.project.rate)
                correction = max(-512, min(512, correction)) if self.transport.callback_time else 0
                frame = max(0, self.transport.position + correction - 512)
                for capture in self.midi_capture.values():
                    capture.event(key, velocity, frame)

    def _pause(self):
        self._read_midi()
        position = self.transport.position
        recorded, error = self.transport.close()
        self.timer.stop()
        for track, capture in self.midi_capture.items():
            notes = capture.finish(position)
            if notes:
                start = min(note.start for note in notes)
                length = max(note.start + note.length for note in notes) - start
                relative = tuple(replace(note, start=note.start - start) for note in notes)
                recorded.setdefault(track, []).append(Clip('MIDI 录音', start, length, notes=relative))
        self.midi_capture.clear()
        if recorded:
            tracks = tuple(track.with_clips((*track.clips, *recorded[track.id])) if track.id in recorded else track
                           for track in self.project.tracks)
            self._submit(replace(self.project, tracks=tracks))
            self.message.setText('录音已插入编曲。循环录制的多个 Take 可在片段属性中切换。')
        if error:
            self.message.setText(error)
        self.play.setText('播放')
        self.record.setText('● 录音')
        for strip in self.strips.values():
            strip.level(0)

    def _stop(self):
        self._pause()
        self._seek(0)

    def _seek(self, position):
        if not self.transport.recording and not self.midi_capture:
            self.transport.seek(position)
            self.timeline.playhead(position)
            self._position()

    def _position(self):
        project = self.project
        frame = self.transport.position
        beats = int(frame / project.beat)
        ms = round(frame * 1000 / project.rate)
        clock = f'{ms // 60000:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}'
        self.position.setText(f'{beats // project.beats_per_bar + 1:03d}.{beats % project.beats_per_bar + 1} · {clock}')

    def _do(self, action, completed, message):
        if self.jobs.busy:
            self.message.setText('请等待当前媒体任务完成。')
            return
        self.on_complete = completed
        self.message.setText(message)
        self.jobs.start(action)

    def _success(self, result):
        completed, self.on_complete = self.on_complete, None
        completed(result)

    def _error(self, message):
        self.on_complete = None
        self.message.setText(message)

    def _with_saved_project(self, action):
        if self.jobs.busy:
            return
        self._pause()
        if self.project == self.saved:
            action()
            return
        confirm = QMessageBox.StandardButton
        result = QMessageBox.question(self, '保存当前工程', '当前工程有未保存的编辑。',
                                      confirm.Save | confirm.Discard | confirm.Cancel, confirm.Save)
        if result == confirm.Save:
            self._save(after=action)
        elif result == confirm.Discard:
            action()

    def _replace_project(self, project, pool, path):
        old = self.pool
        self.pool = pool
        self.history = History(project)
        self.saved = self.autosaved = project
        self.path = path
        self.clipboard = None
        self.selected_track = project.tracks[0].id if project.tracks else ''
        self.selected_clip = ''
        self._seek(0)
        self._redraw()
        old.close()

    def _new(self):
        def create():
            self._replace_project(Project(tracks=(Track('音频轨 1'), Track('乐器轨 1', 'midi'))), MediaPool(), None)
            self.message.setText('已新建工程。')
        self._with_saved_project(create)

    def _open(self, restore=None):
        def choose():
            path = restore or QFileDialog.getOpenFileName(self, '打开工程', '', PROJECT_FILES)[0]
            if not path:
                return
            def opened(result):
                self._replace_project(*result, None if restore else Path(path))
                self.message.setText('工程已打开。')
            self._do(lambda: load_project(path), opened, '正在打开工程与媒体…')
        self._with_saved_project(choose)

    def _save(self, save_as=False, *, after=None):
        path = self.path
        if save_as or path is None:
            chosen, _ = QFileDialog.getSaveFileName(self, '保存工程', f'{self.project.title}.dspproj', PROJECT_FILES)
            if not chosen:
                return
            path = Path(chosen)
        project, pool = self.project, self.pool

        def saved(_):
            self.saved, self.path = project, path
            self._redraw()
            self.message.setText(f'已保存 {path.name}')
            if after is not None and self.project == project:
                after()

        self._do(lambda: save_project(path, project, pool), saved, '正在保存工程…')

    def _autosave(self):
        if self.jobs.busy or self.project == self.autosaved or self.project == self.saved:
            return
        project, pool = self.project, self.pool
        self._do(lambda: save_project(self.autosave_path, project, pool),
                 lambda _: setattr(self, 'autosaved', project), '正在自动保存…')

    def _import_dialog(self):
        paths, _ = QFileDialog.getOpenFileNames(self, '导入音频或 MIDI', '', AUDIO_FILES)
        if paths:
            self._import([Path(path) for path in paths], self.transport.position, self.selected_track)

    def _import(self, paths, start, destination):
        pool, rate = self.pool, self.project.rate

        def read():
            clips = []
            for path in paths:
                if path.suffix.lower() in ('.mid', '.midi'):
                    for channel, notes in midi_clips(path, rate).items():
                        length = max(note.start + note.length for note in notes)
                        clips.append(('midi', Clip(f'{path.stem} · Ch {channel + 1}', start, length, notes=notes)))
                else:
                    asset = pool.import_audio(path, rate)
                    pool.preview(asset)
                    clips.append(('audio', Clip(path.stem, start, len(pool.assets[asset]), asset=asset)))
            return clips

        self._do(read, lambda clips: self._insert_clips(clips, destination), '正在导入和建立波形缩略图…')

    def _insert_formula(self):
        rate = self.project.rate
        dialog = FormulaDialog(self.formula_text, rate=rate, frequency=440, amplitude=.35,
                               seconds=1, parent=self, editable_parameters=True)
        if not dialog.exec():
            return
        self.formula_text = dialog.text
        parameters = dialog.formula, rate, dialog.frequency, dialog.amplitude, dialog.seconds
        pool, start, destination = self.pool, self.transport.position, self.selected_track

        def render():
            samples = formula_audio(*parameters)
            asset = pool.add_samples(samples)
            pool.preview(asset)
            return [('audio', Clip('XeLaTeX 波形', start, len(samples), asset=asset))]

        self._do(render, lambda clips: self._insert_clips(clips, destination), '正在生成公式波形…')

    def _insert_clips(self, clips, destination):
        project = self.project
        for index, (kind, clip) in enumerate(clips):
            track = next((item for item in project.tracks if item.id == destination and item.kind == kind), None)
            if track is None or index > 0:
                track = Track(clip.name, kind)
                project = replace(project, tracks=(*project.tracks, track))
            project = project.replacing(track.with_clips((*track.clips, clip)))
            self.selected_track, self.selected_clip = track.id, clip.id
        self._submit(project)
        self.message.setText(f'已导入 {len(clips)} 个片段。')

    def _midi_export(self):
        path, _ = QFileDialog.getSaveFileName(self, '导出 MIDI', f'{self.project.title}.mid', 'MIDI (*.mid)')
        if path:
            project = self.project
            self._do(lambda: write_midi(path, project), lambda _: self.message.setText('MIDI 已导出。'), '正在写入 MIDI…')

    def _export_dialog(self):
        dialog, form, layout = self._dialog('导出混音')
        encoding = QComboBox()
        encoding.addItems(['WAV · 24-bit PCM', 'WAV · 32-bit float', 'FLAC · 24-bit'])
        only_loop = QCheckBox('仅导出循环区间')
        normalized = QCheckBox('母带响度归一化 · -1 dBTP')
        lufs = decimal(-30, -9, -14, suffix=' LUFS')
        lufs.setEnabled(False)
        normalized.toggled.connect(lufs.setEnabled)
        form.addRow('格式', encoding)
        form.addRow(only_loop)
        form.addRow(normalized)
        form.addRow('目标响度', lufs)
        buttons(dialog, layout)
        if not dialog.exec():
            return
        flac = encoding.currentIndex() == 2
        suffix = 'flac' if flac else 'wav'
        path, _ = QFileDialog.getSaveFileName(self, '导出混音', f'{self.project.title}.{suffix}', f'{suffix.upper()} (*.{suffix})')
        if path:
            project, pool = self.project, self.pool
            route = self.processing()
            bounds = project.loop if only_loop.isChecked() else None
            target = lufs.value() if normalized.isChecked() else None
            subtype = 'FLOAT' if encoding.currentIndex() == 1 else 'PCM_24'

            def finished(result):
                metrics = (f' · {result["lufs"]:.1f} LUFS · {result["true_peak"]:.1f} dBTP'
                           if 'lufs' in result else f' · 导出前峰值 {result["peak"]:.3f}')
                self.message.setText(f'混音已导出 · {result["frames"] / project.rate:.2f} s{metrics}')

            self._do(lambda: export_audio(path, project, pool, subtype=subtype, bounds=bounds, lufs=target, processing=route),
                     finished, '正在离线渲染混音…')

    def _stems(self):
        folder = QFileDialog.getExistingDirectory(self, '选择分轨导出的上级目录')
        if folder:
            project, pool = self.project, self.pool
            route = self.processing()
            destination = Path(folder) / datetime.now().strftime('Stems-%Y%m%d-%H%M%S-%f')

            def render():
                destination.mkdir()
                return export_stems(destination, project, pool, processing=route)

            self._do(render, lambda paths: self.message.setText(f'已导出 {len(paths)} 条带轨道效果的分轨。'),
                     '正在渲染分轨…')

    def close_studio(self):
        self._pause()
        if self.midi:
            self.midi.close()
        if self.project != self.saved:
            save_project(self.autosave_path, self.project, self.pool)
        self.pool.close()
