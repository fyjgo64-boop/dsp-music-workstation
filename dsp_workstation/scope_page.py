from dataclasses import replace
from pathlib import Path

import numpy as np
from PySide6.QtCore import QTimer, Slot
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QVBoxLayout, QWidget,
)
import pyqtgraph as pg

from .dsp import spectrum
from .formula import EXAMPLE, Formula
from .formula_dialog import FormulaDialog
from .motion import MotionButton
from .processing import BACKEND_LABELS
from .scope import ARB_POINTS, FORMULA_WAVE, RATE, STRIDES, WAVES, ScopeSettings, ScopeStream
from .scope_trigger import Sweep, Trigger, TriggerKind
from .uart import ports
from .ui import ACCENT, CYAN, GOLD, chart, curve, decimal, integer, page_layout, panel, status_label, toolbar


SWEEPS = ('自动', '正常', '单次', '自由扫描')
KINDS = ('上升沿', '下降沿', '任意边沿', '进入窗口', '离开窗口', '正脉宽', '负脉宽', '矮脉冲')


class TriggerDialog(QDialog):
    def __init__(self, config, parent):
        super().__init__(parent)
        self.setWindowTitle('示波器触发设置')
        self.config = config
        self.setMinimumWidth(424)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.sweep, self.kind, self.source = QComboBox(), QComboBox(), QComboBox()
        self.sweep.addItems(SWEEPS)
        self.kind.addItems(KINDS)
        self.source.addItems(['CH A · 发生器', 'CH B · 低通'])
        self.sweep.setCurrentIndex(config.sweep)
        self.kind.setCurrentIndex(config.kind)
        self.source.setCurrentIndex(config.source)
        self.level = decimal(-1, 1, config.level, digits=3, step=0.05)
        self.upper = decimal(-1, 1, config.upper, digits=3, step=0.05)
        self.hysteresis = decimal(0, 0.25, config.hysteresis, digits=3, step=0.005)
        self.min_width = decimal(0.02, 1000, config.pulse_min_ms, digits=2, step=0.02, suffix=' ms')
        self.max_width = decimal(0.02, 1000, config.pulse_max_ms, digits=2, step=0.02, suffix=' ms')
        self.holdoff = decimal(0, 1000, config.holdoff_ms, digits=2, suffix=' ms')
        self.pre = integer(0, 90, config.pretrigger, step=5, suffix=' %')
        for name, control in (('扫掠模式', self.sweep), ('触发方式', self.kind), ('触发源', self.source),
                              ('电平 / 下限', self.level), ('窗口上限', self.upper), ('迟滞', self.hysteresis),
                              ('最短脉宽', self.min_width), ('最长脉宽', self.max_width),
                              ('触发释抑', self.holdoff), ('预触发比例', self.pre)):
            form.addRow(name, control)
        self.info = status_label()
        layout.addWidget(self.info)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('应用触发')
        buttons.accepted.connect(self._apply)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.sweep.currentIndexChanged.connect(self._options)
        self.kind.currentIndexChanged.connect(self._options)
        self._options()

    def _options(self):
        swept = self.sweep.currentIndex() != Sweep.FREE
        kind = TriggerKind(self.kind.currentIndex())
        for control in (self.kind, self.source, self.level, self.hysteresis, self.pre, self.holdoff):
            control.setEnabled(swept)
        self.upper.setEnabled(swept and kind in (TriggerKind.ENTER_WINDOW, TriggerKind.EXIT_WINDOW, TriggerKind.RUNT))
        for control in (self.min_width, self.max_width):
            control.setEnabled(swept and kind in (TriggerKind.POSITIVE_WIDTH, TriggerKind.NEGATIVE_WIDTH, TriggerKind.RUNT))
        self.info.setText(('等待边沿或其他有效条件，超时后自动显示采样。', '仅在满足触发条件时更新波形。',
                           '取得一帧后冻结，重新按单次触发即可布防。', '按当前时基连续采样。')[self.sweep.currentIndex()])

    def _apply(self):
        try:
            self.config = Trigger(Sweep(self.sweep.currentIndex()), TriggerKind(self.kind.currentIndex()),
                                  self.source.currentIndex(), self.level.value(), self.upper.value(),
                                  self.hysteresis.value(), self.min_width.value(), self.max_width.value(),
                                  self.holdoff.value(), self.pre.value(), (self.config.arm + 1) & 65535)
        except ValueError as error:
            self.info.setText(str(error))
            return
        self.accept()


class ScopePage(QWidget):
    def __init__(self, endpoint, parent=None):
        super().__init__(parent)
        self.endpoint = endpoint
        self.stream = None
        self.closing = None
        self.start_default = True
        self.last_frame = None
        self.plot_span = None
        self.trigger_config = Trigger()
        self.formula_text = EXAMPLE
        self.formula = Formula(EXAMPLE)
        self.clock = QTimer(self, interval=33)
        self.clock.timeout.connect(self._refresh)

        layout = page_layout(self, '实时仪器', '波形发生器与双通道示波器 · 50 kSa/s')
        bar, actions = toolbar()
        layout.addWidget(bar)
        self.backend = QComboBox()
        for key, label in BACKEND_LABELS:
            self.backend.addItem(label, key)
        self.port = QComboBox()
        self.port.setAccessibleName('ACG720 J2 串口')
        self.backend.currentIndexChanged.connect(self._select_backend)
        self.scan = MotionButton('扫描串口')
        self.scan.clicked.connect(self._scan)
        self.connect = MotionButton('启动', primary=True)
        self.connect.clicked.connect(self._toggle)
        for widget in (self.backend, self.port, self.scan, self.connect):
            actions.addWidget(widget)
        actions.addStretch()
        self.device_status = status_label('就绪')
        self.device_status.setMinimumWidth(174)
        actions.addWidget(self.device_status)

        workspace = QHBoxLayout()
        workspace.setSpacing(12)
        layout.addLayout(workspace, stretch=1)
        controls, control_layout = panel('发生器')
        controls.setFixedWidth(227)
        workspace.addWidget(controls)
        generator = QFormLayout()
        self.waveform = QComboBox()
        self.waveform.addItems(WAVES)
        self.frequency = decimal(1, 10000, 440, digits=2, step=10, suffix=' Hz')
        self.amplitude = decimal(0, 1, 0.8, digits=3, step=0.05)
        self.offset = decimal(-1, 1, 0, digits=3, step=0.05)
        self.duty = decimal(1, 99, 50, digits=1, step=1, suffix=' %')
        self.cutoff = decimal(1, 24999, 1800, step=50, suffix=' Hz')
        for name, control in (('波形', self.waveform), ('频率', self.frequency),
                              ('幅度', self.amplitude), ('直流偏置', self.offset),
                              ('占空比', self.duty), ('低通截止', self.cutoff)):
            generator.addRow(name, control)
        control_layout.addLayout(generator)
        self.formula_button = MotionButton('编辑 XeLaTeX 公式…')
        self.formula_button.clicked.connect(self._formula_dialog)
        control_layout.addWidget(self.formula_button)
        self.enabled = MotionButton('信号输出')
        self.enabled.setCheckable(True)
        self.enabled.setChecked(True)
        control_layout.addWidget(self.enabled)

        scope = QFormLayout()
        self.timebase = QComboBox()
        for stride in STRIDES:
            # Ten divisions cover the same sample span on all four backends.
            self.timebase.addItem(f'{512 * stride / RATE * 100:.3g} ms/div', stride)
        self.timebase.setCurrentIndex(1)
        scope.addRow('时基', self.timebase)
        control_layout.addSpacing(8)
        control_layout.addLayout(scope)
        self.trigger_label = status_label()
        trigger = MotionButton('触发设置…')
        trigger.clicked.connect(self._trigger_dialog)
        control_layout.addWidget(self.trigger_label)
        control_layout.addWidget(trigger)
        self.acquire = MotionButton('连续采集')
        self.acquire.setCheckable(True)
        self.acquire.setChecked(True)
        self.acquire.toggled.connect(self._acquisition)
        self.single_button = MotionButton('单次触发')
        self.single_button.clicked.connect(self._single)
        control_layout.addWidget(self.acquire)
        control_layout.addWidget(self.single_button)
        control_layout.addStretch()
        self.export = MotionButton('导出当前波形 CSV')
        self.export.clicked.connect(self._export)
        self.export.setEnabled(False)
        control_layout.addWidget(self.export)

        graphs = QVBoxLayout()
        graphs.setSpacing(9)
        workspace.addLayout(graphs, stretch=1)
        self.scope_plot = chart('示波器', '时间', 's', '幅度', legend=True)
        self.scope_plot.setYRange(-1.05, 1.05, padding=0)
        self.raw = curve(self.scope_plot, ACCENT, 'CH A · 发生器', live=True)
        self.filtered = curve(self.scope_plot, CYAN, 'CH B · 低通', live=True)
        self.trigger_marker = pg.InfiniteLine(0, angle=90, pen=pg.mkPen(GOLD, width=1.2), label='T')
        self.scope_plot.addItem(self.trigger_marker, ignoreBounds=True)
        self.trigger_marker.hide()
        graphs.addWidget(self.scope_plot, stretch=3)
        self.spectrum_plot = chart('频谱 · Hann', '频率', 'Hz', '幅度', 'dBFS')
        self.spectrum_plot.setYRange(-105, 3, padding=0)
        self.raw_fft = curve(self.spectrum_plot, ACCENT, live=True)
        self.filtered_fft = curve(self.spectrum_plot, CYAN, live=True)
        graphs.addWidget(self.spectrum_plot, stretch=2)
        self.measurements = status_label()
        graphs.addWidget(self.measurements)

        for box in (self.waveform, self.timebase):
            box.currentIndexChanged.connect(self._update_settings)
        for spin in (self.frequency, self.amplitude, self.offset, self.duty, self.cutoff):
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(self._update_settings)
        self.enabled.toggled.connect(self._update_settings)
        self._scan()
        self._select_backend()
        self._update_settings()

    def _scan(self):
        selected = self.port.currentData()
        self.port.clear()
        usb_uart = None
        for device, description in ports():
            self.port.addItem(f'{device} · {description}', device)
            if usb_uart is None and any(chip in description.lower() for chip in ('ch340', 'ch341')):
                usb_uart = device
        index = self.port.findData(selected)
        if index < 0:
            index = self.port.findData(usb_uart)
        self.port.setCurrentIndex(max(0, index))

    def _select_backend(self):
        physical = self.backend.currentData() == 'fpga'
        self.port.setVisible(physical)
        self.scan.setVisible(physical)
        self.formula_button.setToolTip('在板上循环输出公式定义的一个周期' if physical else
                                       '随采样时钟连续计算公式')

    def board_mode(self):
        self.start_default = False
        if self.backend.currentData() == 'fpga' and self.stream is not None:
            return
        if self.stream is not None:
            self.close_stream()
        self._scan()
        self.backend.setCurrentIndex(self.backend.findData('fpga'))

    def select_backend(self, key):
        if self.backend.currentData() != key:
            if self.stream is not None:
                self.close_stream()
            self.backend.setCurrentIndex(self.backend.findData(key))

    def settings(self):
        shape = self.waveform.currentIndex()
        return ScopeSettings(shape, self.frequency.value(), self.amplitude.value(),
                             self.offset.value(), self.duty.value() / 100, self.cutoff.value(),
                             self.enabled.isChecked(), self.acquire.isChecked(),
                             self.timebase.currentData(), self.trigger_config,
                             self.formula if shape == FORMULA_WAVE else None)

    @Slot()
    def _update_settings(self):
        self.duty.setEnabled(self.waveform.currentIndex() == 1)
        self.formula_button.setVisible(self.waveform.currentIndex() == FORMULA_WAVE)
        config = self.trigger_config
        source = 'CH A' if config.source == 0 else 'CH B'
        self.trigger_label.setText(f'{SWEEPS[config.sweep]} · {source} · {KINDS[config.kind]}' if config.sweep != Sweep.FREE
                                   else '自由扫描')
        if self.stream is not None:
            self.stream.settings = self.settings()
            if self.acquire.isChecked() and config.sweep != Sweep.FREE:
                self.device_status.setText('等待触发')

    def _acquisition(self, checked):
        self.acquire.setText('连续采集' if checked else '采集冻结')
        if checked:
            self.trigger_config = replace(self.trigger_config, arm=(self.trigger_config.arm + 1) & 65535)
        self._update_settings()

    def _single(self):
        self.trigger_config = replace(self.trigger_config, sweep=Sweep.SINGLE, arm=(self.trigger_config.arm + 1) & 65535)
        self.acquire.blockSignals(True)
        self.acquire.setChecked(True)
        self.acquire.blockSignals(False)
        self.acquire.setText('单次已布防')
        self._update_settings()

    def _trigger_dialog(self):
        dialog = TriggerDialog(self.trigger_config, self)
        if dialog.exec():
            self.trigger_config = dialog.config
            self._update_settings()

    def _formula_dialog(self):
        dialog = FormulaDialog(self.formula_text, rate=RATE, frequency=self.frequency.value(),
                               amplitude=self.amplitude.value(), parent=self,
                               period_points=ARB_POINTS if self.backend.currentData() == 'fpga' else None)
        if dialog.exec():
            self.formula_text, self.formula = dialog.text, dialog.formula
            self._update_settings()

    def _toggle(self):
        if self.stream is not None:
            self.close_stream()
            return
        if self.closing is not None:
            return
        self.start_default = False
        self.last_frame = None
        self.plot_span = None
        self.export.setEnabled(False)
        for line in (self.raw, self.filtered, self.raw_fft, self.filtered_fft):
            line.clear()
        self.measurements.clear()
        self.stream = ScopeStream(self.backend.currentData(), self.settings(),
                                  endpoint=self.endpoint(), port=self.port.currentData())
        self.device_status.setText('正在启动实时后端…')
        self.connect.setText('断开')
        self.backend.setEnabled(False)
        self.port.setEnabled(False)
        self.scan.setEnabled(False)
        self.clock.start()

    def close_stream(self):
        if self.stream is not None:
            self.stream.stop.set()
            if self.backend.currentData() == 'fpga' and self.stream.thread.is_alive():
                self.closing = self.stream
                self.connect.setEnabled(False)
            self.stream = None
        if self.closing is None:
            self.clock.stop()
        self.backend.setEnabled(True)
        self.port.setEnabled(True)
        self.scan.setEnabled(True)
        self.connect.setText('启动')
        self.device_status.setText('已断开')

    def showEvent(self, event):
        super().showEvent(event)
        if self.start_default:
            QTimer.singleShot(0, self._start_default)

    def _start_default(self):
        if self.isVisible() and self.start_default and self.backend.currentData() == 'cpp':
            self._toggle()

    @Slot()
    def _refresh(self):
        if self.stream is None:
            if self.closing is not None and not self.closing.thread.is_alive():
                self.closing = None
                self.connect.setEnabled(True)
                self.clock.stop()
            return
        if self.stream.error:
            error = self.stream.error
            self.close_stream()
            self.device_status.setText(error)
            return
        frame = self.stream.frame
        if not self.isVisible():
            return
        if frame is None or frame is self.last_frame:
            if self.stream.ready and frame is None and self.acquire.isChecked():
                self.device_status.setText('等待触发' if self.trigger_config.sweep != Sweep.FREE else '正在采集')
            return
        if self.last_frame and (frame.serial, frame.hdmi) == (self.last_frame.serial, self.last_frame.hdmi):
            return
        self.last_frame = frame
        self.export.setEnabled(True)
        self._plot_frame(frame)
        if frame.single_done:
            self.acquire.blockSignals(True)
            self.acquire.setChecked(False)
            self.acquire.blockSignals(False)
            self.acquire.setText('采集冻结')
            self.device_status.setText('单次采集完成')
        else:
            trigger = '已触发' if frame.aligned else '扫描'
            if frame.hdmi is None:
                timing = f'{frame.compute_ms:.2f} ms/块 · 超时 {frame.missed}'
            else:
                timing = 'HDMI1 已接入' if frame.hdmi else 'HDMI1 未检测到显示器'
            self.device_status.setText(f'{trigger} · {timing}')

    def _plot_frame(self, frame):
        offset = frame.trigger_index if frame.trigger_index is not None else 0
        count, rate = len(frame.samples), frame.sample_rate
        span = (count, rate, offset)
        if self.plot_span != span:
            self.plot_span = span
            self.time_values = (np.arange(count) - offset) / rate
            self.scope_plot.setXRange(self.time_values[0], self.time_values[-1], padding=0)
            self.spectrum_plot.setXRange(0, rate / 2, padding=0)
        self.trigger_marker.setVisible(frame.aligned)
        self.raw.setData(self.time_values, frame.samples[:, 0])
        self.filtered.setData(self.time_values, frame.samples[:, 1])
        frequencies, levels = spectrum(frame.samples, rate, per_channel=True)
        self.raw_fft.setData(frequencies, levels[:, 0])
        self.filtered_fft.setData(frequencies, levels[:, 1])
        peak_to_peak = np.ptp(frame.samples, axis=0)
        rms = np.sqrt(np.mean(frame.samples ** 2, axis=0))
        self.measurements.setText(f'CH A　峰峰值 {peak_to_peak[0]:.3f}　RMS {rms[0]:.3f}   '
                                  f'CH B　峰峰值 {peak_to_peak[1]:.3f}　RMS {rms[1]:.3f}   '
                                  f'显示采样率 {frame.sample_rate / 1000:.2f} kSa/s')

    def _export(self):
        frame = self.last_frame
        if frame is None:
            return
        destination, _ = QFileDialog.getSaveFileName(self, '导出示波器波形', 'scope.csv', 'CSV (*.csv)')
        if destination:
            try:
                offset = frame.trigger_index if frame.trigger_index is not None else 0
                time = (np.arange(len(frame.samples)) - offset) / frame.sample_rate
                np.savetxt(Path(destination), np.column_stack((time, frame.samples)), delimiter=',',
                           header='seconds,channel_a,channel_b', comments='')
            except OSError as error:
                self.device_status.setText(str(error))
