from dataclasses import dataclass
from functools import lru_cache
from time import perf_counter

import numpy as np
from scipy import signal
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QGridLayout, QHBoxLayout, QSizePolicy, QWidget,
)

from .dsp import WINDOWS, lowpass, magnitude_db, preview_waveform, spectrum
from .formula import EXAMPLE, Formula
from .formula_dialog import FormulaDialog
from .motion import MotionButton
from .ui import (
    BLUE, CYAN, GOLD, MUTED, VIOLET, JobRunner, chart, curve, decimal, integer, page_layout, panel,
    status_label, toolbar,
)


@dataclass(frozen=True)
class LabSettings:
    rate: int
    frequencies: tuple[float, ...]
    formula: Formula | None
    frequency: float
    amplitude: float
    samples: int
    fft_points: int
    cutoff: float
    order: int
    window: str


@lru_cache(maxsize=8)
def lab_filter(rate, cutoff, order, window):
    h = lowpass(rate, cutoff, order, window)
    frequency, gain = signal.freqz(h, worN=2048, fs=rate)
    return h, (frequency, magnitude_db(gain))


def observe(settings, end, processing=None):
    rate = settings.rate
    count = min(end, settings.samples)
    long_count = min(end, settings.fft_points)
    # Include the causal FIR history ahead of the displayed window.
    start = max(0, end - max(long_count, count + settings.order))
    if settings.formula is not None:
        data = settings.formula.sample_range(start, end - start, rate=rate,
                                             frequency=settings.frequency, amplitude=settings.amplitude)
    else:
        indices = np.arange(start, end, dtype=np.float64)
        data = np.zeros_like(indices)
        for frequency in settings.frequencies:
            data += np.cos((2 * np.pi * frequency / rate) * indices)
        if settings.frequencies:
            data *= 0.8 / len(settings.frequencies)
    h, response = lab_filter(rate, settings.cutoff, settings.order, settings.window)
    inputs = data[-count:]
    history = data[-count - settings.order:]
    if processing is None:
        filtered = signal.convolve(history, h, mode='full')[:len(history)][-count:]
    else:
        filtered = processing.fir(history, h)[-count:]
    time_in, wave_in = preview_waveform(inputs[:, None], rate)
    time_out, wave_out = preview_waveform(filtered[:, None], rate)
    span = (count - 1) / rate
    wave = ((time_in - span, wave_in), (time_out - span, wave_out))
    frequency, levels = spectrum(np.column_stack((inputs, filtered)), rate, settings.fft_points, per_channel=True)
    padded = (frequency, levels[:, 0])
    original = padded if count == settings.fft_points else spectrum(inputs, rate)
    longer = original if count == long_count else spectrum(data[-long_count:], rate)
    return wave, (padded, (frequency, levels[:, 1]), original, longer), response, count, long_count


class LabPage(QWidget):
    def __init__(self, processing=lambda: None):
        super().__init__()
        self.processing = processing
        self.formula_text = EXAMPLE
        self.formula = None
        self.formula_frequency = 400.0
        self.formula_amplitude = 0.7
        self.plan = None
        self.source = None
        self.previous_response = None
        self.generation = 0
        self.jobs = JobRunner(self)
        self.jobs.succeeded.connect(self._render)
        self.jobs.failed.connect(self._failed)
        self.clock = QTimer(self, interval=42)
        self.clock.timeout.connect(self._capture)
        self.configure = QTimer(self, interval=65, singleShot=True)
        self.configure.timeout.connect(self.refresh)
        layout = page_layout(self, "基础 DSP 实验台",
                             "采样、频谱与窗函数 FIR")
        action_bar, actions = toolbar()
        layout.addWidget(action_bar)
        controls = QHBoxLayout()
        controls.setSpacing(10)
        layout.addLayout(controls)

        source, source_layout = panel("采样与频率")
        source_form = QFormLayout()
        source_layout.addLayout(source_form)
        self.rate = integer(100, 192000, 8000, step=1000, suffix=" Hz")
        self.frequencies = [decimal(0, 96000, frequency, suffix=" Hz")
                            for frequency in (400, 1000, 2500)]
        frequency_row = QHBoxLayout()
        for widget in self.frequencies:
            widget.setToolTip("频率设为 0 时关闭该分量")
            widget.setMinimumWidth(86)
            widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            frequency_row.addWidget(widget)
        source_form.addRow("采样率", self.rate)
        source_form.addRow("三频", frequency_row)
        controls.addWidget(source, 3)

        observation, observation_layout = panel("观测与 FFT")
        observation_form = QFormLayout()
        observation_layout.addLayout(observation_form)
        self.samples = integer(16, 65536, 128, step=128)
        self.fft_points = integer(128, 131072, 1024, step=256)
        observation_form.addRow("实采点数", self.samples)
        observation_form.addRow("FFT 点数", self.fft_points)
        controls.addWidget(observation, 2)

        fir, fir_layout = panel("低通 FIR")
        fir_form = QFormLayout()
        fir_layout.addLayout(fir_form)
        self.window = QComboBox()
        for caption, key in WINDOWS.items():
            self.window.addItem(caption, key)
        self.cutoff = decimal(1, 3999, 1300, step=100, suffix=" Hz")
        self.order = integer(2, 4096, 64, step=2)
        self.order.setToolTip("使用偶数阶 FIR，便于按整数样本计算群时延")
        fir_form.addRow("窗函数", self.window)
        fir_form.addRow("截止频率", self.cutoff)
        fir_form.addRow("阶数", self.order)
        controls.addWidget(fir, 2)

        for caption, action in (
            ("常规三音", lambda: self._preset((400, 1000, 2500), 8000)),
            ("近频双音", lambda: self._preset((1000, 1030, 0), 8000)),
            ("混叠示例", lambda: self._preset((400, 1000, 2500), 4000)),
        ):
            button = MotionButton(caption)
            button.clicked.connect(action)
            actions.addWidget(button)
        formula = MotionButton('XeLaTeX 公式…')
        formula.clicked.connect(self._formula_dialog)
        actions.addWidget(formula)
        actions.addStretch()
        self.live = MotionButton('连续采集', primary=True)
        self.live.setCheckable(True)
        self.live.setChecked(True)
        self.live.toggled.connect(self._acquisition)
        actions.addWidget(self.live)

        graphs = QGridLayout()
        graphs.setHorizontalSpacing(12)
        graphs.setVerticalSpacing(12)
        for index in range(2):
            graphs.setRowStretch(index, 1)
            graphs.setColumnStretch(index, 1)
        layout.addLayout(graphs, stretch=1)
        wave = chart("输入与输出波形", "时间", "s", "振幅", legend=True)
        analysis = chart("滤波前后频谱", "频率", "Hz", "幅度", "dBFS", legend=True)
        self.resolution_plot = chart("补零和延长观测", "频率", "Hz", "幅度", "dBFS", legend=True)
        response = chart("FIR 幅频响应", "频率", "Hz", "增益", "dB")
        for index, plot in enumerate((wave, analysis, self.resolution_plot, response)):
            graphs.addWidget(plot, index // 2, index % 2)
        self.wave_plot = wave
        self.analysis_plot = analysis
        self.wave_in = curve(wave, MUTED, "输入", live=True)
        self.wave_out = curve(wave, CYAN, "输出", live=True)
        self.spec_in = curve(analysis, MUTED, "输入", live=True)
        self.spec_out = curve(analysis, CYAN, "输出", live=True)
        self.original = curve(self.resolution_plot, BLUE, "实采 N 点", live=True)
        self.padded = curve(self.resolution_plot, GOLD, "N 点补零", dashed=True, live=True)
        self.longer = curve(self.resolution_plot, VIOLET, "延长至 FFT 点数", live=True)
        for line in (self.spec_in, self.spec_out, self.original, self.padded, self.longer):
            line.setDownsampling(auto=True, method='peak')
            line.setClipToView(True)
        self.response = curve(response, CYAN)
        self.status = status_label()
        summary, summary_layout = toolbar()
        summary_layout.addWidget(self.status)
        layout.addWidget(summary)

        self.rate.valueChanged.connect(self._limit_cutoff)
        self.samples.valueChanged.connect(self.fft_points.setMinimum)
        for value in (self.rate, *self.frequencies, self.samples, self.fft_points, self.cutoff, self.order):
            value.setKeyboardTracking(False)
            value.valueChanged.connect(self._schedule_configuration)
        self.window.currentIndexChanged.connect(self._schedule_configuration)
        self.refresh()

    def _limit_cutoff(self, sample_rate):
        self.cutoff.setMaximum(sample_rate / 2 - 0.1)

    def _preset(self, frequencies, rate):
        self.formula = None
        self.rate.setValue(rate)
        for field, frequency in zip(self.frequencies, frequencies):
            field.setValue(frequency)
        self.samples.setValue(128)
        self.fft_points.setValue(1024)
        self.cutoff.setValue(1300)
        self.refresh()

    def _formula_dialog(self):
        dialog = FormulaDialog(self.formula_text, rate=self.rate.value(), frequency=self.formula_frequency,
                               amplitude=self.formula_amplitude, parent=self, editable_parameters=True)
        if dialog.exec():
            self.formula_text, self.formula = dialog.text, dialog.formula
            self.formula_frequency, self.formula_amplitude = dialog.frequency, dialog.amplitude
            self.refresh()

    def _schedule_configuration(self, *_):
        self.configure.start()

    def refresh(self):
        self.configure.stop()
        self.generation += 1
        self.requested_end = -1
        fs = self.rate.value()
        frequencies = tuple(field.value() for field in self.frequencies if field.value()) if self.formula is None else ()
        n, fft_points = self.samples.value(), self.fft_points.value()
        order = self.order.value()
        if order % 2:
            self.plan = None
            self.status.setText("请设置偶数阶 FIR。")
            return
        source = (fs, frequencies, self.formula, self.formula_frequency, self.formula_amplitude)
        if self.source != source:
            self.source = source
            self.started = perf_counter()
        self.plan = LabSettings(*source, n, fft_points, self.cutoff.value(), order, self.window.currentData())
        self.wave_plot.setXRange(-(n - 1) / fs, 0, padding=0)
        self.analysis_plot.setXRange(0, fs / 2, padding=0)
        if len(frequencies) > 1 and max(frequencies) - min(frequencies) <= 100 and max(frequencies) < fs / 2:
            self.resolution_plot.setXRange(max(0, min(frequencies) - 145),
                                           min(fs / 2, max(frequencies) + 145), padding=0)
        else:
            self.resolution_plot.setXRange(0, fs / 2, padding=0)
        aliases = [f"{f:g} → {abs((f + fs / 2) % fs - fs / 2):g} Hz"
                   for f in frequencies if f > fs / 2]
        alias_text = f"　混叠 {'，'.join(aliases)}" if aliases else ""
        self.description = (
            f"{'公式' if self.formula else '预置信号'}　目标观测 {n / fs:.4f} s　"
            f"补零频点间距 {fs / fft_points:.3f} Hz　"
            f"FIR 群时延 {order // 2} 样本（{order * 500 / fs:.2f} ms）{alias_text}"
        )
        self._capture()

    def _acquisition(self, running):
        self.live.setText('连续采集' if running else '采集冻结')
        if running and self.isVisible():
            self.clock.start()
        else:
            self.clock.stop()

    def showEvent(self, event):
        super().showEvent(event)
        if self.live.isChecked():
            self.clock.start()

    def hideEvent(self, event):
        self.clock.stop()
        super().hideEvent(event)

    def _capture(self):
        if self.plan is None or self.jobs.busy or not (self.isVisible() and self.live.isChecked()):
            return
        plan = self.plan
        end = int((perf_counter() - self.started) * plan.rate)
        if end < 2 or end == self.requested_end:
            return
        self.requested_end = end
        generation = self.capture_generation = self.generation
        route = self.processing()
        self.jobs.start(lambda: (generation, observe(plan, end, route)))

    def _render(self, result):
        generation, frame = result
        if generation != self.generation or not (self.isVisible() and self.live.isChecked()):
            return
        wave, spectra, response, count, long_count = frame
        self.wave_in.setData(*wave[0])
        self.wave_out.setData(*wave[1])
        for line, values in zip((self.spec_in, self.spec_out, self.original, self.longer), spectra):
            line.setData(*values)
        self.padded.setData(*spectra[0])
        if self.previous_response is not response:
            self.previous_response = response
            self.response.setData(*response)
        status = (f'{self.description}　已采 {count}/{self.plan.samples} 点 · '
                  f'频点间距 {self.plan.rate / count:.3f} Hz　长窗 {long_count}/{self.plan.fft_points} 点')
        if self.status.text() != status:
            self.status.setText(status)

    def _failed(self, error):
        if self.capture_generation == self.generation:
            self.live.setChecked(False)
            self.status.setText(error)
