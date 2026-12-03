from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QHBoxLayout, QLabel, QProgressBar, QSlider, QVBoxLayout, QWidget,
)

from .audio import demo_samples, formula_audio
from .dsp import WINDOWS, magnitude_db
from .equalizer import CENTERS, EQ_ORDER, EQ_RATE, EqualizerPlayer, equalizer_plan, export_equalizer
from .formula import EXAMPLE
from .formula_dialog import FormulaDialog
from .motion import MotionButton
from .sound_io import AudioDeviceError
from .studio_model import MediaPool
from .ui import CYAN, GOLD, JobRunner, chart, curve, page_layout, panel, status_label, toolbar


FFT_SIZE = 4096
FREQUENCIES = np.fft.rfftfreq(FFT_SIZE, 1 / EQ_RATE)
FFT_WINDOW = np.hanning(FFT_SIZE + 1)[:-1].astype(np.float32)
WATERFALL_FREQUENCIES = np.geomspace(25, EQ_RATE / 2, 160)
PRESETS = (('平直', (0, 0, 0, 0, 0, 0)), ('重低音', (8, 5, 0, -2, -2, 0)),
           ('清晰', (-3, -2, 0, 3, 3, 0)), ('明亮', (-3, -1, 0, 2, 5, 4)),
           ('柔和', (2, 1, 0, -1, -3, -4)))


class ConsolePage(QWidget):
    def __init__(self, processing=lambda: None):
        super().__init__()
        self.processing = processing
        self.player = None
        self.pool = None
        self.formula_text = EXAMPLE
        self.jobs = JobRunner(self)
        self.jobs.succeeded.connect(self._completed)
        self.jobs.failed.connect(self._error)
        self.jobs.busy_changed.connect(self._busy)
        self.timer = QTimer(self, interval=40)
        self.timer.timeout.connect(self._update_monitor)
        self.debounce = QTimer(self, singleShot=True, interval=40)
        self.debounce.timeout.connect(self._apply_equalizer)
        self.water = np.full((80, 160), -96, dtype=np.float32)
        self.last_sequence = -1
        self.gains = []
        self.values = []
        layout = page_layout(self, '声谱 · 数字调音台', '六段实时均衡、输入输出分析与试听')
        top, actions = toolbar()
        layout.addWidget(top)
        self.asset = QLabel()
        self.asset.setObjectName('sectionTitle')
        actions.addWidget(self.asset, stretch=1)
        self.play = MotionButton('播放', primary=True)
        self.stop = MotionButton('停止')
        demo = MotionButton('内置演示')
        self.open = MotionButton('导入音频')
        self.formula_button = MotionButton('XeLaTeX 公式…')
        self.export = MotionButton('导出 WAV')
        full = MotionButton('全屏')
        for control, handler in ((self.play, self._play), (self.stop, self._stop), (demo, self._demo),
                                 (self.open, self._load), (self.formula_button, self._formula),
                                 (self.export, self._export), (full, self._fullscreen)):
            control.clicked.connect(handler)
            actions.addWidget(control)

        progress_bar, progress = toolbar()
        layout.addWidget(progress_bar)
        self.time = status_label('00:00')
        self.duration = status_label('00:00')
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setAccessibleName('播放位置')
        self.seek.setRange(0, 10000)
        self.seek.sliderReleased.connect(self._seek)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setAccessibleName('播放音量')
        self.volume.setRange(0, 100)
        self.volume.setValue(75)
        self.volume.setFixedWidth(100)
        self.volume.valueChanged.connect(self._listen)
        progress.addWidget(self.time)
        progress.addWidget(self.seek, stretch=1)
        progress.addWidget(self.duration)
        progress.addWidget(status_label('音量'))
        progress.addWidget(self.volume)

        body = QHBoxLayout()
        body.setSpacing(12)
        layout.addLayout(body, stretch=1)
        graphs = QVBoxLayout()
        graphs.setSpacing(8)
        body.addLayout(graphs, stretch=6)
        self.fft = chart('实时频谱 · 4096 点 FFT', '频率', 'Hz', '幅度', 'dBFS', legend=True)
        self.fft.setLogMode(x=True)
        self.fft.setXRange(np.log10(25), np.log10(EQ_RATE / 2), padding=0)
        self.fft.setYRange(-100, 3, padding=0)
        self.spec_a = curve(self.fft, GOLD, '原声', live=True)
        self.spec_b = curve(self.fft, CYAN, '处理后', live=True)
        graphs.addWidget(self.fft, stretch=2)

        self.wave = chart('输入 / 输出时域波形', '时间', 's', '幅度', legend=True)
        self.wave_a = curve(self.wave, GOLD, '输入', live=True)
        self.wave_b = curve(self.wave, CYAN, '输出', live=True)
        self.wave.setYRange(-1.05, 1.05, padding=0)
        graphs.addWidget(self.wave, stretch=2)
        waterfall = chart('处理后频谱瀑布图', '频率', 'Hz', '历史', 's')
        waterfall.setLogMode(x=True)
        self.heat = pg.ImageItem(axisOrder='row-major')
        self.heat.setLookupTable(pg.ColorMap([0., .4, .72, 1.],
                                            [(238, 246, 250), (128, 194, 206),
                                             (41, 102, 141), (20, 36, 64)]).getLookupTable())
        waterfall.addItem(self.heat)
        waterfall.setXRange(np.log10(25), np.log10(EQ_RATE / 2), padding=0)
        waterfall.setYRange(-3.2, 0, padding=0)
        graphs.addWidget(waterfall, stretch=2)

        settings = QVBoxLayout()
        settings.setSpacing(8)
        body.addLayout(settings, stretch=4)
        eq, eq_layout = panel('六段均衡器')
        settings.addWidget(eq)
        mode_row = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItem('IIR 峰值均衡', 'iir')
        self.mode.addItem('FIR 线性相位', 'fir')
        self.mode.currentIndexChanged.connect(self._schedule_eq)
        self.bypass = MotionButton('A/B · 处理后')
        self.bypass.setCheckable(True)
        self.bypass.toggled.connect(self._listen)
        mode_row.addWidget(self.mode, stretch=1)
        mode_row.addWidget(self.bypass)
        eq_layout.addLayout(mode_row)

        presets = QHBoxLayout()
        presets.setSpacing(4)
        for label, values in PRESETS:
            button = MotionButton(label)
            button.clicked.connect(lambda checked=False, gains=values: self._preset(gains))
            presets.addWidget(button)
        eq_layout.addLayout(presets)
        bands = QHBoxLayout()
        bands.setSpacing(4)
        for frequency in CENTERS:
            strip = QVBoxLayout()
            label = status_label('0.0 dB')
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setWordWrap(False)
            value = QSlider(Qt.Orientation.Vertical)
            value.setRange(-120, 120)
            value.setTickPosition(QSlider.TickPosition.TicksBothSides)
            value.setTickInterval(60)
            value.setFixedHeight(89)
            value.setAccessibleName(f'{frequency} Hz 增益')
            value.valueChanged.connect(self._schedule_eq)
            caption = status_label(f'{frequency} Hz' if frequency < 1000 else f'{frequency / 1000:g} kHz')
            caption.setWordWrap(False)
            caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
            strip.addWidget(label)
            strip.addWidget(value, alignment=Qt.AlignmentFlag.AlignCenter)
            strip.addWidget(caption)
            bands.addLayout(strip, stretch=1)
            self.gains.append(value)
            self.values.append(label)
        eq_layout.addLayout(bands)
        options = QHBoxLayout()
        self.window = QComboBox()
        for label, key in WINDOWS.items():
            self.window.addItem(label, key)
        self.window.currentIndexChanged.connect(self._schedule_eq)
        self.timebase = QComboBox()
        for count in (512, 1024, 4096):
            self.timebase.addItem(f'{count} 点时基', count)
        self.timebase.setCurrentIndex(1)
        self.timebase.currentIndexChanged.connect(self._new_timebase)
        options.addWidget(self.window)
        options.addWidget(self.timebase)
        eq_layout.addLayout(options)
        self.algorithm = status_label()
        eq_layout.addWidget(self.algorithm)

        self.response = chart('滤波器幅频响应', '频率', 'Hz', '增益', 'dB')
        self.response.setLogMode(x=True)
        self.response.setXRange(np.log10(25), np.log10(EQ_RATE / 2), padding=0)
        self.response.setYRange(-16, 16, padding=0)
        ticks = [(np.log10(frequency), str(frequency) if frequency < 1000 else f'{frequency / 1000:g}k')
                 for frequency in (30, 100, 500, 1000, 5000, 10000, 20000)]
        for graph in (self.fft, waterfall, self.response):
            axis = graph.getAxis('bottom')
            axis.enableAutoSIPrefix(False)
            axis.setTicks([ticks])
        self.response_line = curve(self.response, CYAN)
        settings.addWidget(self.response, stretch=1)
        meter, meters = panel('信号电平 · RMS dBFS')
        settings.addWidget(meter)
        self.meters = []
        for label in ('输入', '输出'):
            row = QHBoxLayout()
            row.addWidget(status_label(label))
            bar = QProgressBar()
            bar.setAccessibleName(label + ' RMS')
            bar.setRange(0, 600)
            bar.setTextVisible(False)
            bar.setFixedHeight(8)
            bar.setObjectName('studioMeter')
            db = status_label('−∞')
            db.setMinimumWidth(47)
            row.addWidget(bar, stretch=1)
            row.addWidget(db)
            meters.addLayout(row)
            self.meters.append((bar, db))
        self.stats = status_label()
        layout.addWidget(self.stats)
        self._demo()

    def _fullscreen(self):
        window = self.window()
        window.showNormal() if window.isFullScreen() else window.showFullScreen()

    def _schedule_eq(self):
        for label, control in zip(self.values, self.gains):
            label.setText(f'{control.value() / 10:+.1f} dB')
        self.debounce.start()

    def _preset(self, gains):
        for control, gain in zip(self.gains, gains):
            control.setValue(round(gain * 10))

    def _plan(self):
        return equalizer_plan(EQ_RATE, [control.value() / 10 for control in self.gains],
                              self.mode.currentData(), self.window.currentData())

    def _apply_equalizer(self):
        plan = self._plan()
        exact = plan.mode == 'fir'
        self.window.setEnabled(exact)
        self.algorithm.setText(f'{EQ_ORDER + 1} 抽头 · {1000 * plan.delay / plan.rate:.2f} ms 群时延 · 文件播放已对齐'
                               if exact else '6 个 IIR 二阶节 · 峰值均衡')
        frequencies = WATERFALL_FREQUENCIES
        self.response_line.setData(frequencies, magnitude_db(plan.response(frequencies)))
        if self.player is not None:
            self.player.plan = plan

    def _listen(self):
        bypass = self.bypass.isChecked()
        self.bypass.setText('A/B · 原声' if bypass else 'A/B · 处理后')
        if self.player is not None:
            self.player.listen = bypass, self.volume.value() / 100

    def _new_timebase(self):
        self.wave.setXRange(-(self.timebase.currentData() - 1) / EQ_RATE, 0, padding=0)
        self.last_sequence = -1
        self._update_monitor()

    def _demo(self):
        if not self.jobs.busy:
            samples, _ = demo_samples()
            self._replace(samples, '节奏序曲 · 内置演示', None)

    def _replace(self, samples, title, pool):
        self.close_audio()
        self.pool = pool
        self.player = EqualizerPlayer(samples, self._plan())
        self.asset.setText(title)
        self._apply_equalizer()
        self._listen()
        self.water.fill(-96)
        self._draw_waterfall()
        for line in (self.wave_a, self.wave_b, self.spec_a, self.spec_b):
            line.clear()
        self.last_sequence = -1
        self.play.setText('播放')
        self._new_timebase()

    def _load(self):
        path, _ = QFileDialog.getOpenFileName(self, '导入音频', '', '音频 (*.wav *.flac *.aiff *.ogg *.mp3)')
        if not path:
            return

        def read():
            pool = MediaPool()
            try:
                asset = pool.import_audio(path, EQ_RATE)
                return pool.assets[asset], Path(path).stem, pool
            except Exception:
                pool.close()
                raise

        if self.jobs.start(read):
            self.pending = 'load'

    def _formula(self):
        dialog = FormulaDialog(self.formula_text, rate=EQ_RATE, frequency=440, amplitude=.35,
                               seconds=6, parent=self, editable_parameters=True)
        if not dialog.exec():
            return
        self.formula_text = dialog.text
        parameters = dialog.formula, EQ_RATE, dialog.frequency, dialog.amplitude, dialog.seconds

        def generate():
            return formula_audio(*parameters), 'XeLaTeX 公式波形', None

        if self.jobs.start(generate):
            self.pending = 'load'

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(self, '导出处理后的音频', 'SpectraLab.wav', 'WAV (*.wav)')
        if path:
            samples, plan = self.player.program.dry, self._plan()
            route = self.processing()
            if self.jobs.start(lambda: export_equalizer(path, samples, plan, route)):
                self.pending = 'export'

    def _completed(self, value):
        if self.pending == 'load':
            self._replace(*value)
        elif self.pending == 'play':
            try:
                self.player.processing = value
                self.player.start()
                self.timer.start()
                self._update_monitor()
            except (AudioDeviceError, OSError) as error:
                self._error(str(error))
        else:
            self.stats.setText('处理后的 24-bit WAV 已导出。')

    def _busy(self, active):
        self.open.setEnabled(not active)
        self.formula_button.setEnabled(not active)
        self.export.setEnabled(not active)
        self.play.setEnabled(not active)

    def _error(self, error):
        self.stats.setText(error)

    def _play(self):
        try:
            if self.player.active:
                self.player.pause()
            else:
                route = self.processing()
                if route is None:
                    self.player.start()
                    self.timer.start()
                elif not self.jobs.busy:
                    def prepare():
                        route.fir(np.zeros((16, 2)), (1.0,))
                        return route
                    self.stats.setText('正在准备音频计算后端…')
                    if self.jobs.start(prepare):
                        self.pending = 'play'
                    return
            self._update_monitor()
        except (AudioDeviceError, OSError) as error:
            self._error(str(error))

    def _stop(self):
        self.player.rewind()
        self._update_monitor()

    def _seek(self):
        try:
            self.player.seek(round(len(self.player.program.dry) * self.seek.value() / 10000))
            self.last_sequence = -1
            self._update_monitor()
        except AudioDeviceError as error:
            self._error(str(error))

    @staticmethod
    def _format_time(samples):
        sec = int(samples / EQ_RATE)
        return f'{sec // 60:02d}:{sec % 60:02d}'

    def _update_monitor(self):
        player = self.player
        if player is None or not self.isVisible():
            return
        if player.error:
            error, player.error = player.error, ''
            player.pause()
            self.timer.stop()
            self.play.setText('播放')
            self.stats.setText(error)
            return
        self.play.setText('暂停' if player.active else '播放')
        if not player.active:
            self.timer.stop()
        if not self.seek.isSliderDown():
            self.seek.setValue(round(player.position * 10000 / len(player.program.dry)))
        self.time.setText(self._format_time(player.position))
        self.duration.setText(self._format_time(len(player.program.dry)))
        if self.last_sequence == player.monitor.sequence:
            return
        frames = player.monitor.snapshot()
        self.last_sequence = player.monitor.sequence
        if frames is None:
            self.stats.setText(f'{EQ_RATE:,} Hz · 立体声')
            for bar, label in self.meters:
                bar.setValue(0)
                label.setText('−∞')
            return
        mono = (frames[:, ::2] + frames[:, 1::2]) * .5
        wave = mono[-self.timebase.currentData():]
        seconds = (np.arange(len(wave)) - len(wave) + 1) / EQ_RATE
        self.wave_a.setData(seconds, wave[:, 0])
        self.wave_b.setData(seconds, wave[:, 1])
        window = FFT_WINDOW if len(frames) == FFT_SIZE else np.hanning(len(frames) + 1)[:-1]
        if len(frames) < 2:
            return
        bins = np.abs(np.fft.rfft(frames * window[:, None], FFT_SIZE, axis=0))
        fft = np.sqrt(np.mean(bins.reshape(-1, 2, 2) ** 2, axis=2)) * (2 / window.sum())
        fft[0] *= .5
        fft[-1] *= .5
        values = magnitude_db(fft)
        self.spec_a.setData(FREQUENCIES[1:], values[1:, 0])
        self.spec_b.setData(FREQUENCIES[1:], values[1:, 1])
        self.water[:-1] = self.water[1:]
        self.water[-1] = np.interp(WATERFALL_FREQUENCIES, FREQUENCIES, values[:, 1])
        self._draw_waterfall()
        rms = 10 * np.log10(np.maximum(np.mean(frames.reshape(-1, 2, 2) ** 2, axis=(0, 2)), 1e-12))
        for (bar, label), db in zip(self.meters, rms):
            bar.setValue(max(0, min(600, round(10 * (db + 60)))))
            label.setText(f'{db:.1f}')
        peak = int(np.argmax(fft[1:, 1])) + 1
        dominant = f'{FREQUENCIES[peak]:.1f} Hz' if fft[peak, 1] > 1e-6 else '—'
        self.stats.setText(f'{EQ_RATE:,} Hz · 主频 {dominant} · 输出 RMS {rms[1]:.1f} dBFS · 削波块 {player.clipped_blocks}')

    def _draw_waterfall(self):
        self.heat.setImage(self.water, autoLevels=False, levels=(-96, 0))
        left, right = np.log10(WATERFALL_FREQUENCIES[[0, -1]])
        self.heat.setRect(QRectF(left, -3.2, right - left, 3.2))

    def showEvent(self, event):
        super().showEvent(event)
        if self.player is not None and self.player.active:
            self.timer.start()
        QTimer.singleShot(0, self._update_monitor)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def close_audio(self):
        self.timer.stop()
        if self.player is not None:
            self.player.close()
            self.player = None
        if self.pool is not None:
            self.pool.close()
            self.pool = None
