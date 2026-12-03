from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QPlainTextEdit, QVBoxLayout,
)

from .formula import Formula
from .ui import decimal, status_label


class FormulaDialog(QDialog):
    def __init__(self, text, *, rate, frequency, amplitude, parent,
                 editable_parameters=False, period_points=None, seconds=None):
        super().__init__(parent)
        self.setWindowTitle('函数发生器 · XeLaTeX 数学公式')
        self.resize(630, 354)
        self.rate = rate
        self.frequency = frequency
        self.amplitude = amplitude
        self.seconds = seconds
        self.period_points = period_points
        self.formula = None
        layout = QVBoxLayout(self)
        layout.addWidget(status_label(
            r't 为秒，n 为样点，fs 为采样率。支持 \sin、\frac、\sqrt 和 cases 分段。'))
        if period_points is not None:
            layout.addWidget(status_label(f'FPGA 按 1/f 秒取 {period_points} 点，下载后在板上循环输出。'))
        self.editor = QPlainTextEdit(text)
        self.editor.setAccessibleName('XeLaTeX 数学公式')
        layout.addWidget(self.editor, stretch=1)
        self.frequency_field = self.amplitude_field = self.duration_field = None
        if editable_parameters or seconds is not None:
            form = QFormLayout()
            if editable_parameters:
                self.frequency_field = decimal(0.01, 96000, frequency, digits=2, suffix=' Hz')
                self.amplitude_field = decimal(0, 1000, amplitude, digits=3)
                form.addRow('基频 f', self.frequency_field)
                form.addRow('幅值 A', self.amplitude_field)
            if seconds is not None:
                self.duration_field = decimal(0.05, 30, seconds, digits=2, suffix=' s')
                form.addRow('时长', self.duration_field)
            layout.addLayout(form)
        self.feedback = status_label()
        layout.addWidget(self.feedback)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel)
        apply = buttons.button(QDialogButtonBox.StandardButton.Apply)
        apply.setText('应用公式')
        apply.clicked.connect(self._apply)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def text(self):
        return self.editor.toPlainText()

    def _apply(self):
        if self.frequency_field is not None:
            self.frequency = self.frequency_field.value()
            self.amplitude = self.amplitude_field.value()
        if self.duration_field is not None:
            self.seconds = self.duration_field.value()
        parameters = dict(rate=self.rate, frequency=self.frequency, amplitude=self.amplitude)
        try:
            formula = Formula(self.text)
            if self.period_points is None:
                count = min(1024, round(self.rate * self.seconds)) if self.seconds is not None else 1024
                formula.sample_range(0, count, **parameters)
            else:
                formula.period(self.period_points, **parameters)
        except (ValueError, RecursionError) as error:
            self.feedback.setText(str(error))
            return
        self.formula = formula
        self.accept()
