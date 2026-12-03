import numpy as np
from scipy import signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGridLayout, QHBoxLayout,
    QPlainTextEdit, QSizePolicy, QVBoxLayout, QWidget,
)

from .dsp import WINDOWS, lowpass, magnitude_db, preview_waveform, spectrum, tones
from .formula import Formula
from .motion import MotionButton
from .ui import (
    BLUE, CYAN, GOLD, MUTED, VIOLET, chart, curve, decimal, integer, page_layout, panel,
    status_label, toolbar,
)


class LabPage(QWidget):
    def __init__(self):
        super().__init__()
        self.formula_text = r'x(t)=A\sin(2\pi f t)+\frac{A}{3}\sin(6\pi f t)'
        self.formula = None
        self.formula_frequency = 400.0
        self.formula_amplitude = 0.7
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
        refresh = MotionButton("计算并绘图", primary=True)
        refresh.clicked.connect(self.refresh)
        actions.addWidget(refresh)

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
        self.wave_in = curve(wave, MUTED, "输入")
        self.wave_out = curve(wave, CYAN, "输出")
        self.spec_in = curve(analysis, MUTED, "输入")
        self.spec_out = curve(analysis, CYAN, "输出")
        self.original = curve(self.resolution_plot, BLUE, "实采 N 点")
        self.padded = curve(self.resolution_plot, GOLD, "N 点补零", dashed=True)
        self.longer = curve(self.resolution_plot, VIOLET, "延长至 FFT 点数")
        self.response = curve(response, CYAN)
        self.status = status_label()
        summary, summary_layout = toolbar()
        summary_layout.addWidget(self.status)
        layout.addWidget(summary)

        self.rate.valueChanged.connect(self._limit_cutoff)
        self.samples.valueChanged.connect(self.fft_points.setMinimum)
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
        dialog = QDialog(self)
        dialog.setWindowTitle('函数发生器 · XeLaTeX 数学公式')
        dialog.resize(630, 360)
        layout = QVBoxLayout(dialog)
        layout.addWidget(status_label(r't 为秒，n 为样点，fs 为采样率。支持 \frac、\sin、\sqrt、\operatorname 和 cases 分段。'))
        editor = QPlainTextEdit(self.formula_text)
        editor.setAccessibleName('XeLaTeX 数学公式')
        layout.addWidget(editor)
        frequency = decimal(0.01, 96000, self.formula_frequency, digits=2, suffix=' Hz')
        amplitude = decimal(0, 1000, self.formula_amplitude, digits=3)
        form = QFormLayout()
        form.addRow('基频 f', frequency)
        form.addRow('幅值 A', amplitude)
        layout.addLayout(form)
        feedback = status_label()
        layout.addWidget(feedback)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)

        def apply():
            try:
                parsed = Formula(editor.toPlainText())
                time = np.arange(self.fft_points.value()) / self.rate.value()
                parsed.samples(time, rate=self.rate.value(), frequency=frequency.value(), amplitude=amplitude.value())
            except (ValueError, RecursionError) as error:
                feedback.setText(str(error))
                return
            self.formula_text, self.formula = editor.toPlainText(), parsed
            self.formula_frequency, self.formula_amplitude = frequency.value(), amplitude.value()
            dialog.accept()
            self.refresh()

        buttons.button(QDialogButtonBox.StandardButton.Apply).setText('应用公式')
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(apply)
        buttons.rejected.connect(dialog.reject)
        dialog.exec()

    def refresh(self):
        fs = self.rate.value()
        frequencies = [field.value() for field in self.frequencies if field.value()]
        n, fft_points = self.samples.value(), self.fft_points.value()
        order = self.order.value()
        if order % 2:
            self.status.setText("请设置偶数阶 FIR。")
            return
        # Use the same reference phase at the center of both observation intervals.
        if self.formula is None:
            _, x = tones(frequencies or [0], fs, n, centered=True)
            _, extended = tones(frequencies or [0], fs, fft_points, centered=True)
            if not frequencies:
                x.fill(0)
                extended.fill(0)
        else:
            try:
                parameters = dict(rate=fs, frequency=self.formula_frequency, amplitude=self.formula_amplitude)
                x = self.formula.samples(np.arange(n) / fs, **parameters)
                extended = self.formula.samples(np.arange(fft_points) / fs, **parameters)
            except ValueError as error:
                self.status.setText(str(error))
                return
            frequencies = []
        h = lowpass(fs, self.cutoff.value(), order, self.window.currentData())
        y = signal.lfilter(h, [1.0], x)
        self.wave_in.setData(*preview_waveform(x[:, None], fs))
        self.wave_out.setData(*preview_waveform(y[:, None], fs))
        self.spec_in.setData(*spectrum(x, fs, fft_points))
        self.spec_out.setData(*spectrum(y, fs, fft_points))
        self.original.setData(*spectrum(x, fs))
        self.padded.setData(*spectrum(x, fs, fft_points))
        self.longer.setData(*spectrum(extended, fs))
        frequency, gain = signal.freqz(h, worN=2048, fs=fs)
        self.response.setData(frequency, magnitude_db(gain))
        if len(frequencies) > 1 and max(frequencies) - min(frequencies) <= 100 and max(frequencies) < fs / 2:
            self.resolution_plot.setXRange(max(0, min(frequencies) - 145),
                                           min(fs / 2, max(frequencies) + 145), padding=0)
        else:
            self.resolution_plot.setXRange(0, fs / 2, padding=0)
        aliases = [f"{f:g} → {abs((f + fs / 2) % fs - fs / 2):g} Hz"
                   for f in frequencies if f > fs / 2]
        alias_text = f"　混叠 {'，'.join(aliases)}" if aliases else ""
        self.status.setText(
            f"观测 {n / fs:.4f} s　实采频点间距 {fs / n:.3f} Hz　"
            f"补零频点间距 {fs / fft_points:.3f} Hz　"
            f"FIR 群时延 {order // 2} 样本（{order * 500 / fs:.2f} ms）{alias_text}"
        )
