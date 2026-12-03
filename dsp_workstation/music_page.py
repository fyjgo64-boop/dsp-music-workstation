from pathlib import Path

import numpy as np
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QSlider, QWidget,
)

from .audio import AudioPlayer, demo_program, formula_audio, load_program
from .dsp import WINDOWS, prepare_program, spectrum
from .formula import EXAMPLE
from .formula_dialog import FormulaDialog
from .motion import MotionButton, PlaybackProgress
from .sound_io import AudioDeviceError
from .ui import (
    BLUE, CYAN, JobRunner, chart, curve, decimal, integer, page_layout, panel, status_label,
)


def _clock(seconds):
    minutes, remainder = divmod(int(seconds), 60)
    return f"{minutes:02d}:{remainder:02d}"


class MusicPage(QWidget):
    def __init__(self, processing=lambda: None):
        super().__init__()
        self.processing = processing
        self.program_route = None
        self.play_after_preparation = False
        self.player = None
        self._source_name = ""
        self._monitor_sequence = None
        self.formula_text = EXAMPLE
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
        self.formula_button = MotionButton('XeLaTeX 公式…')
        self.formula_button.clicked.connect(self._load_formula)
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
        playback.addWidget(self.formula_button)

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
        self.wave = chart('输入 / 输出实时波形', '时间', 's', '振幅', legend=True)
        self.wave.setYRange(-1.05, 1.05, padding=0)
        self.wave_in = curve(self.wave, BLUE, '原声', live=True)
        self.wave_out = curve(self.wave, CYAN, '监听输出', live=True)
        self.output_plot = chart("输出实时频谱", "频率", "Hz", "幅度", "dBFS")
        self.output_line = curve(self.output_plot, CYAN, live=True)
        charts_layout.addWidget(self.wave, stretch=1)
        charts_layout.addWidget(self.output_plot, stretch=1)
        work_area.addWidget(charts, stretch=1)
        work_area.addWidget(mixing)
        self.status = status_label()
        layout.addWidget(self.status)

        self.timer = QTimer(self, interval=40)
        self.timer.timeout.connect(self._refresh_monitor)
        self._enable_controls(False)
        QTimer.singleShot(0, self._load_demo)

    def _parameters(self):
        low, high, order = self.low.value(), self.high.value(), self.order.value()
        if low >= high or order % 2:
            raise ValueError("设置递增的分频点和偶数阶 FIR。")
        return low, high, order, self.window.currentData()

    def _prepare(self, name, loader, *, play=False):
        if self.jobs.busy:
            return
        try:
            options = self._parameters()
            if self.player is not None:
                self.player.pause()
        except (ValueError, AudioDeviceError) as error:
            self.status.setText(str(error))
            return
        self.status.setText("正在读取并计算三路分频…")
        route = self.processing()
        self.play_after_preparation = play

        def prepare():
            program = loader(*options, processing=route)
            dry = program.dry
            low, middle, high = program.bands
            error = 0.0
            for start in range(0, len(dry), 65536):
                block = slice(start, start + 65536)
                error = max(error, float(np.max(np.abs(low[block] + middle[block] + high[block] - dry[block]))))
            return name, program, error, route

        self.jobs.start(prepare)

    def _open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择音频", "", "WAV 音频 (*.wav);;所有文件 (*)")
        if path:
            self._prepare(Path(path).name,
                          lambda *options, **kwargs: load_program(path, *options, adjust_crossover=True, **kwargs))

    def _load_demo(self):
        if not self.jobs.busy:
            # The demo always uses its original sample rate, regardless of the previous file.
            self.low.setMaximum(23999)
            self.high.setMaximum(23999)
            self._prepare("立体声三音样例", demo_program)

    def _load_formula(self):
        rate = 48000
        dialog = FormulaDialog(self.formula_text, rate=rate, frequency=440, amplitude=.35,
                               seconds=6, parent=self, editable_parameters=True)
        if dialog.exec():
            self.formula_text = dialog.text
            parameters = dialog.formula, rate, dialog.frequency, dialog.amplitude, dialog.seconds
            self.low.setMaximum(rate / 2 - 1)
            self.high.setMaximum(rate / 2 - 1)
            self._prepare('XeLaTeX 公式波形',
                          lambda *options, **kwargs: prepare_program(formula_audio(*parameters), rate, *options, **kwargs))

    def _rebuild(self, *, play=False):
        if self.player is not None:
            source = self.player.program
            self._prepare(self._source_name,
                          lambda *options, **kwargs: prepare_program(source.dry, source.sample_rate, *options, **kwargs),
                          play=play)

    def _program_ready(self, result):
        name, program, error, self.program_route = result
        if self.player is not None:
            self.player.close()
        self.player = AudioPlayer(program)
        self._source_name = name
        limit = max(2, np.floor(program.sample_rate / 2 * 10 - 1) / 10)
        self.low.setMaximum(limit)
        self.high.setMaximum(limit)
        self.low.setValue(program.crossover[0])
        self.high.setValue(program.crossover[1])
        self.wave_in.clear()
        self.wave_out.clear()
        self.wave.setXRange(-1023 / program.sample_rate, 0, padding=0)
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
        if self.play_after_preparation:
            self.play_after_preparation = False
            self._toggle_play()

    def _preparation_failed(self, detail):
        self.status.setText(f"分频失败。{detail}")

    def _enable_controls(self, busy):
        self.open_button.setEnabled(not busy)
        self.demo_button.setEnabled(not busy)
        self.formula_button.setEnabled(not busy)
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
        elif self.program_route is not self.processing():
            self._rebuild(play=True)
            return
        else:
            try:
                self.player.start()
                self.timer.start()
            except (ValueError, AudioDeviceError, OSError) as error:
                self.status.setText(f"无法打开音频输出。{error}")
        self._refresh_monitor()

    def _rewind(self):
        if self.player is not None:
            self.player.rewind()
            self.wave_in.clear()
            self.wave_out.clear()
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
        if not player.active:
            self.timer.stop()
        self.progress.setValue(round(player.position * 1000 / frames))
        self.playback_time.setText(f"{_clock(player.position / fs)} / {_clock(frames / fs)}")
        sequence = player.monitor.sequence
        if sequence != self._monitor_sequence:
            recent = player.monitor.snapshot()
            if recent is not None:
                channels = player.program.dry.shape[1]
                wave = recent[-1024:]
                seconds = (np.arange(len(wave)) - len(wave) + 1) / fs
                self.wave_in.setData(seconds, wave[:, :channels].mean(axis=1))
                self.wave_out.setData(seconds, wave[:, channels:].mean(axis=1))
                if len(recent) > 1:
                    self.output_line.setData(*spectrum(recent[:, channels:], fs))
                self._monitor_sequence = sequence
        if player.clipped_blocks or player.underruns:
            self.status.setText(f"输出削顶块 {player.clipped_blocks}　音频欠载 {player.underruns}。"
                                "削顶时可降低总输出增益。")

    def showEvent(self, event):
        super().showEvent(event)
        if self.player is not None and self.player.active:
            self.timer.start()
        QTimer.singleShot(0, self._refresh_monitor)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def close_audio(self):
        self.timer.stop()
        if self.player is not None:
            self.player.close()
