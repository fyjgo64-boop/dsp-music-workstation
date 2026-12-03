from pathlib import Path

import numpy as np
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QSlider, QWidget,
)
import pyqtgraph as pg
from sounddevice import PortAudioError

from .audio import AudioPlayer, demo_program, load_program
from .dsp import WINDOWS, prepare_program, preview_waveform, spectrum
from .motion import MotionButton, PlaybackProgress
from .ui import (
    BLUE, CYAN, GOLD, JobRunner, chart, curve, decimal, integer, page_layout, panel, status_label,
)


def _clock(seconds):
    minutes, remainder = divmod(int(seconds), 60)
    return f"{minutes:02d}:{remainder:02d}"


class MusicPage(QWidget):
    def __init__(self):
        super().__init__()
        self.player = None
        self._source_name = ""
        self._monitor_sequence = None
        self.jobs = JobRunner(self)
        self.jobs.succeeded.connect(self._program_ready)
        self.jobs.failed.connect(self._preparation_failed)
        self.jobs.busy_changed.connect(self._enable_controls)

        layout = page_layout(self, "音乐音效站",
                             "三路互补 FIR · 实时混音与原声试听")
        transport, transport_layout = panel(None)
        layout.addWidget(transport)
        track_row = QHBoxLayout()
        self.track = status_label()
        self.track.setObjectName("trackName")
        self.playback_time = QLabel("00:00 / 00:00")
        self.playback_time.setObjectName("number")
        track_row.addWidget(self.track, stretch=1)
        track_row.addWidget(self.playback_time)
        transport_layout.addLayout(track_row)
        self.progress = PlaybackProgress()
        transport_layout.addWidget(self.progress)
        playback = QHBoxLayout()
        transport_layout.addLayout(playback)
        self.open_button = MotionButton("打开 WAV")
        self.open_button.clicked.connect(self._open_file)
        self.demo_button = MotionButton("加载试听样例")
        self.demo_button.clicked.connect(self._load_demo)
        self.play_button = MotionButton("播放", primary=True)
        self.play_button.clicked.connect(self._toggle_play)
        self.rewind_button = MotionButton("回到开头")
        self.rewind_button.clicked.connect(self._rewind)
        self.bypass = MotionButton("原声 A/B")
        self.bypass.setCheckable(True)
        self.bypass.toggled.connect(self._update_gains)
        for button in (self.play_button, self.rewind_button, self.bypass):
            playback.addWidget(button)
        playback.addStretch()
        playback.addWidget(self.open_button)
        playback.addWidget(self.demo_button)

        work_area = QHBoxLayout()
        work_area.setSpacing(12)
        layout.addLayout(work_area, stretch=1)
        mixing, mixing_layout = panel("分频与混音")
        mixing.setMinimumWidth(300)
        mixing.setMaximumWidth(340)
        settings = QFormLayout()
        mixing_layout.addLayout(settings)
        self.low = decimal(1, 100000, 250, step=25, suffix=" Hz")
        self.high = decimal(2, 100000, 4000, step=250, suffix=" Hz")
        self.order = integer(2, 4096, 1024, step=2)
        self.window = QComboBox()
        for name, key in WINDOWS.items():
            self.window.addItem(name, key)
        settings.addRow("低 / 中分频点", self.low)
        settings.addRow("中 / 高分频点", self.high)
        settings.addRow("FIR 阶数", self.order)
        settings.addRow("窗函数", self.window)
        self.apply_button = MotionButton("重新分频")
        self.apply_button.clicked.connect(self._rebuild)
        mixing_layout.addWidget(self.apply_button)
        self.solo = QComboBox()
        self.solo.addItems(["全频段", "独听低频", "独听中频", "独听高频"])
        self.solo.currentIndexChanged.connect(self._update_gains)
        mixing_layout.addWidget(self.solo)

        self.gains = []
        self.values = []
        self.mutes = []
        for index, name in enumerate(("低频", "中频", "高频", "总输出")):
            row = QHBoxLayout()
            caption = QLabel(name)
            caption.setMinimumWidth(48)
            row.addWidget(caption)
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(-48, 24 if index < 3 else 12)
            slider.setValue(0)
            slider.setAccessibleName(f"{name}增益")
            slider.valueChanged.connect(self._update_gains)
            row.addWidget(slider, stretch=1)
            self.gains.append(slider)
            reading = QLabel("+0.0 dB")
            reading.setObjectName("number")
            reading.setMinimumWidth(63)
            row.addWidget(reading)
            self.values.append(reading)
            if index < 3:
                mute = QCheckBox("静音")
                mute.toggled.connect(self._update_gains)
                row.addWidget(mute)
                self.mutes.append(mute)
            mixing_layout.addLayout(row)
        reset = MotionButton("增益归零")
        reset.clicked.connect(self._reset_gains)
        mixing_layout.addWidget(reset)
        mixing_layout.addStretch()

        charts, charts_layout = panel(None)
        wave = chart("原始音频", "时间", "s", "振幅")
        self.wave_line = curve(wave, BLUE)
        self.cursor = pg.InfiniteLine(angle=90, pen=pg.mkPen(GOLD, width=1.4))
        wave.addItem(self.cursor)
        self.cursor.setZValue(10)
        self.output_plot = chart("输出实时频谱", "频率", "Hz", "幅度", "dBFS")
        self.output_line = curve(self.output_plot, CYAN)
        charts_layout.addWidget(wave, stretch=1)
        charts_layout.addWidget(self.output_plot, stretch=1)
        work_area.addWidget(charts, stretch=1)
        work_area.addWidget(mixing)
        self.status = status_label()
        layout.addWidget(self.status)

        self.timer = QTimer(self, interval=85)
        self.timer.timeout.connect(self._refresh_monitor)
        self.timer.start()
        self._enable_controls(False)
        QTimer.singleShot(0, self._load_demo)

    def _parameters(self):
        low, high, order = self.low.value(), self.high.value(), self.order.value()
        if low >= high or order % 2:
            raise ValueError("设置递增的分频点和偶数阶 FIR。")
        return low, high, order, self.window.currentData()

    def _prepare(self, name, loader):
        if self.jobs.busy:
            return
        try:
            options = self._parameters()
            if self.player is not None:
                self.player.pause()
        except (ValueError, PortAudioError) as error:
            self.status.setText(str(error))
            return
        self.status.setText("正在读取并计算三路分频…")

        def prepare():
            program = loader(*options)
            dry = program.dry
            low, middle, high = program.bands
            error = 0.0
            for start in range(0, len(dry), 65536):
                block = slice(start, start + 65536)
                error = max(error, float(np.max(np.abs(low[block] + middle[block] + high[block] - dry[block]))))
            return name, program, preview_waveform(dry, program.sample_rate), error

        self.jobs.start(prepare)

    def _open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择音频", "", "WAV 音频 (*.wav);;所有文件 (*)")
        if path:
            self._prepare(Path(path).name, lambda *options: load_program(path, *options, adjust_crossover=True))

    def _load_demo(self):
        if not self.jobs.busy:
            # The demo always uses its original sample rate, regardless of the previous file.
            self.low.setMaximum(23999)
            self.high.setMaximum(23999)
            self._prepare("立体声三音样例", demo_program)

    def _rebuild(self):
        if self.player is not None:
            source = self.player.program
            self._prepare(self._source_name,
                          lambda *options: prepare_program(source.dry, source.sample_rate, *options))

    def _program_ready(self, result):
        name, program, preview, error = result
        if self.player is not None:
            self.player.close()
        self.player = AudioPlayer(program)
        self._source_name = name
        limit = max(2, np.floor(program.sample_rate / 2 * 10 - 1) / 10)
        self.low.setMaximum(limit)
        self.high.setMaximum(limit)
        self.low.setValue(program.crossover[0])
        self.high.setValue(program.crossover[1])
        self.wave_line.setData(*preview)
        self.output_line.setData([], [])
        self.output_plot.setXRange(0, program.sample_rate / 2, padding=0)
        self.output_plot.setYRange(-120, 0, padding=0)
        self._monitor_sequence = None
        self.track.setText(f"{name} · {program.sample_rate:g} Hz · {program.dry.shape[1]} 声道")
        self.status.setText(f"三段 0 dB 重合成峰值误差 {error:.2g}　"
                            f"已对齐 FIR 时延 {program.delay_samples} 样本")
        self._update_gains()
        self._enable_controls(False)
        self._refresh_monitor()

    def _preparation_failed(self, detail):
        self.status.setText(f"分频失败。{detail}")

    def _enable_controls(self, busy):
        self.open_button.setEnabled(not busy)
        self.demo_button.setEnabled(not busy)
        for button in (self.play_button, self.rewind_button, self.apply_button):
            button.setEnabled(not busy and self.player is not None)

    def _update_gains(self, *_):
        values = [slider.value() / 2 for slider in self.gains]
        for view, value in zip(self.values, values):
            view.setText(f"{value:+.1f} dB")
        if self.player is not None:
            selection = self.solo.currentIndex()
            self.player.set_gains(values[:3], values[3], bypass=self.bypass.isChecked(),
                                  solo=selection - 1 if selection else None,
                                  muted=tuple(i for i, box in enumerate(self.mutes) if box.isChecked()))

    def _reset_gains(self):
        for slider in self.gains:
            slider.setValue(0)
        for mute in self.mutes:
            mute.setChecked(False)
        self.solo.setCurrentIndex(0)
        self.bypass.setChecked(False)
        self._update_gains()

    def _toggle_play(self):
        if self.player is None:
            return
        if self.player.active:
            self.player.pause()
        else:
            try:
                self.player.start()
            except (ValueError, PortAudioError, OSError) as error:
                self.status.setText(f"无法打开音频输出。{error}")
        self._refresh_monitor()

    def _rewind(self):
        if self.player is not None:
            self.player.rewind()
            self.output_line.setData([], [])
            self._monitor_sequence = None
            self._refresh_monitor()

    def _refresh_monitor(self):
        player = self.player
        if player is None or not self.isVisible():
            return
        frames = len(player.program.dry)
        fs = player.program.sample_rate
        self.play_button.setText("暂停" if player.active else "播放")
        self.cursor.setValue(player.position / fs)
        self.progress.setValue(round(player.position * 1000 / frames))
        self.playback_time.setText(f"{_clock(player.position / fs)} / {_clock(frames / fs)}")
        sequence = player.monitor.sequence
        if sequence != self._monitor_sequence:
            recent = player.monitor.snapshot()
            if recent is not None:
                self.output_line.setData(*spectrum(recent, fs))
                self._monitor_sequence = sequence
        if player.clipped_blocks or player.underruns:
            self.status.setText(f"输出削顶块 {player.clipped_blocks}　音频欠载 {player.underruns}。"
                                "削顶时可降低总输出增益。")

    def close_audio(self):
        self.timer.stop()
        if self.player is not None:
            self.player.close()
