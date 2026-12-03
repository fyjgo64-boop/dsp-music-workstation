from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

import numpy as np
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from .backends import BENCHMARK_RATE, benchmark_case, load_matlab_file, matlab_request, native_status, run_benchmark
from .formula import EXAMPLE, Formula
from .formula_dialog import FormulaDialog
from .matlab_ssh import MatlabEndpoint
from .motion import MotionButton
from .processing import BACKEND_LABELS
from .ui import CYAN, MUTED, JobRunner, chart, curve, decimal, integer, page_layout, panel, status_label, toolbar


BACKENDS = (("SciPy", "scipy"), *((label, key) for key, label in BACKEND_LABELS), ("MATLAB · SSH", "matlab"))


class EndpointDialog(QDialog):
    def __init__(self, endpoint, parent):
        super().__init__(parent)
        self.setWindowTitle("远端 MATLAB 连接")
        self.setMinimumWidth(670)
        self.endpoint = None
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.host = QLineEdit(endpoint.host if endpoint else "")
        self.host.setPlaceholderText("用户@主机名，或 SSH 别名")
        self.port = integer(1, 65535, endpoint.port if endpoint else 22)
        self.project = QLineEdit(endpoint.project_dir if endpoint else "")
        self.project.setPlaceholderText(r"D:\Projects\dsp-workstation")
        self.identity = QLineEdit(endpoint.identity_file if endpoint else "")
        self.known_hosts = QLineEdit(endpoint.known_hosts_file if endpoint else "")
        self.alias = QLineEdit(endpoint.host_key_alias if endpoint else "")
        self.executable = QLineEdit(endpoint.matlab_executable if endpoint else "matlab.exe")
        form.addRow("SSH 登录地址", self.host)
        form.addRow("端口", self.port)
        form.addRow("远端项目目录", self.project)
        form.addRow("本机私钥路径", self._browse_row(self.identity, "选择 SSH 私钥"))
        form.addRow("主机密钥记录", self._browse_row(self.known_hosts, "选择主机密钥记录"))
        form.addRow("主机密钥别名", self.alias)
        form.addRow("远端 MATLAB", self.executable)
        self.error = status_label("私钥与主机密钥记录留空时使用 OpenSSH 的本机配置。")
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse_row(self, field, title):
        row = QHBoxLayout()
        row.addWidget(field)
        choose = MotionButton("浏览")
        choose.clicked.connect(lambda: self._choose_file(field, title))
        row.addWidget(choose)
        return row

    def _choose_file(self, field, title):
        path, _ = QFileDialog.getOpenFileName(self, title, field.text())
        if path:
            field.setText(path)

    def _save(self):
        try:
            self.endpoint = MatlabEndpoint(
                host=self.host.text().strip(), port=self.port.value(),
                project_dir=self.project.text().strip(), identity_file=self.identity.text().strip(),
                known_hosts_file=self.known_hosts.text().strip(), host_key_alias=self.alias.text().strip(),
                matlab_executable=self.executable.text().strip(),
            )
        except ValueError as error:
            self.error.setText(str(error))
        else:
            self.accept()


@dataclass(frozen=True)
class Comparison:
    key: str
    sample_rate: int
    shape: tuple[int, int]
    reference: np.ndarray
    result: object
    error: float
    matched: bool

    @classmethod
    def check(cls, key, case, result):
        reference = case.reference
        error = float(np.max(np.abs(reference - result.y)))
        # Board samples use scaled Q28 arithmetic. Reserve the double precision
        # comparison for the CPU, GPU and MATLAB implementations.
        if key == 'fpga':
            matched = error <= 3e-6 * max(1.0, float(np.max(np.abs(reference))))
        else:
            matched = np.allclose(reference, result.y, rtol=1e-10, atol=1e-11)
        return cls(key, case.fs, case.x.shape, reference, result, error, matched)


class BenchmarkPage(QWidget):
    def __init__(self, config_path, *, routes=None):
        super().__init__()
        self.config_path = Path(config_path)
        self.endpoint = None
        self.routes = routes if routes is not None else {}
        self.playing = None
        self.formula_text = EXAMPLE
        self.formula_parameters = Formula(EXAMPLE), 440, .8
        self.clock = QTimer(self, interval=40)
        self.clock.timeout.connect(self._play_frame)
        self.jobs = JobRunner(self)
        self.jobs.succeeded.connect(self._completed)
        self.jobs.failed.connect(self._failed)
        self.jobs.busy_changed.connect(self._controls_enabled)
        layout = page_layout(self, "多后端性能对比", "同一组双精度双声道 FIR 的结果校验与计时")

        control_bar, controls = toolbar()
        layout.addWidget(control_bar)
        self.backends = QComboBox()
        for name, key in BACKENDS:
            self.backends.addItem(name, key)
        self.backends.setCurrentIndex(1)
        self.seconds = decimal(0.1, 10, 10, step=0.5, suffix=" s")
        self.order = integer(2, 4096, 1024, step=2)
        self.repeats = integer(1, 12, 3)
        self.source = QComboBox()
        self.source.addItems(('预置信号', 'XeLaTeX 公式'))
        for label, widget in (("后端", self.backends), ("信号时长", self.seconds),
                              ("FIR 阶数", self.order), ("重复", self.repeats)):
            controls.addWidget(QLabel(label))
            controls.addWidget(widget)
        controls.addStretch()
        controls.addWidget(self.source)
        self.run_button = MotionButton("运行对比", primary=True)
        self.run_button.clicked.connect(self._run)
        controls.addWidget(self.run_button)

        remote_bar, remote = toolbar()
        layout.addWidget(remote_bar)
        self.config_button = MotionButton("MATLAB 连接设置")
        self.config_button.clicked.connect(self._configure)
        self.export_button = MotionButton("导出 MAT 请求")
        self.export_button.clicked.connect(self._export)
        self.import_button = MotionButton("导入 MAT 结果")
        self.import_button.clicked.connect(self._import)
        self.formula_button = MotionButton('编辑 XeLaTeX 公式…')
        self.formula_button.clicked.connect(self._formula_dialog)
        for button in (self.config_button, self.export_button, self.import_button, self.formula_button):
            remote.addWidget(button)
        self.connection = status_label()
        remote.addWidget(self.connection, stretch=1)

        self.table = QTableWidget(len(BACKENDS), 6)
        self.table.setHorizontalHeaderLabels(("后端", "设备 / 算法", "计算中位数 ms",
                                              "总耗时 ms", "峰值误差", "核对"))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setMinimumSectionSize(105)
        for column in (0, 2, 3, 4, 5):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (2, 3, 4):
            self.table.horizontalHeaderItem(column).setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setMinimumHeight(212)
        self.table.setMaximumHeight(220)
        results, results_layout = panel(None)
        results_layout.addWidget(self.table)
        layout.addWidget(results)
        self._reset_results()

        self.plot = chart("通道 1 · FIR 输出实时回放", "时间", "s", "振幅", legend=True)
        self.reference_line = curve(self.plot, MUTED, "SciPy 参考", dashed=True, live=True)
        self.result_line = curve(self.plot, CYAN, "所选后端", live=True)
        layout.addWidget(self.plot, stretch=1)
        self.status = status_label()
        self.status.setText("C++ 扩展已加载。" if native_status() else "C++ 扩展需先构建。")
        layout.addWidget(self.status)
        for field in (self.seconds, self.order, self.repeats):
            field.valueChanged.connect(self._reset_results)
        self.source.currentIndexChanged.connect(self._reset_results)
        self._load_configuration()

    def _load_configuration(self):
        if self.config_path.is_file():
            try:
                self.endpoint = MatlabEndpoint.read(self.config_path)
            except (ValueError, TypeError, OSError) as error:
                self.connection.setText(f"MATLAB 配置读取失败。{error}")
                return
        self._connection_label()

    def _connection_label(self):
        self.connection.setText(f"SSH 已配置 · {self.endpoint.host}:{self.endpoint.port}"
                                if self.endpoint else "MATLAB 支持 SSH 运行或 MAT 文件交接。")

    def _configure(self):
        dialog = EndpointDialog(self.endpoint, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            dialog.endpoint.write(self.config_path)
        except OSError as error:
            self.status.setText(f"MATLAB 配置保存失败。{error}")
            return
        self.endpoint = dialog.endpoint
        self._connection_label()

    def _reset_results(self, *_):
        self.playing = None
        self.clock.stop()
        for row, (name, _) in enumerate(BACKENDS):
            for column, value in enumerate((name, "—", "—", "—", "—", "待运行")):
                self._set_cell(row, column, value)
        if hasattr(self, "reference_line"):
            self.reference_line.setData([], [])
            self.result_line.setData([], [])

    def _case_settings(self):
        if self.order.value() % 2:
            self.status.setText("请设置偶数阶 FIR。")
            return None
        formula = self.formula_parameters if self.source.currentIndex() == 1 else ()
        return self.seconds.value(), self.order.value(), *formula

    def _formula_dialog(self):
        _, frequency, amplitude = self.formula_parameters
        dialog = FormulaDialog(self.formula_text, rate=BENCHMARK_RATE, frequency=frequency,
                               amplitude=amplitude, parent=self, editable_parameters=True)
        if dialog.exec():
            self.formula_text = dialog.text
            self.formula_parameters = dialog.formula, dialog.frequency, dialog.amplitude
            if self.source.currentIndex() == 1:
                self._reset_results()
            else:
                self.source.setCurrentIndex(1)

    def _run(self):
        settings = self._case_settings()
        if settings is None:
            return
        key, count, endpoint = self.backends.currentData(), self.repeats.value(), self.endpoint
        route = self.routes.get(key)
        if key == "matlab" and endpoint is None:
            self.status.setText("请先配置远端 MATLAB，或用 MAT 文件交接。")
            return

        def compare():
            case = benchmark_case(*settings)
            result = route.benchmark(case, count) if route else run_benchmark(case, key, count, endpoint=endpoint)
            return Comparison.check(key, case, result)

        self.status.setText(f"正在运行 {self.backends.currentText()}，共 {count} 次…")
        self.jobs.start(compare)

    def choose_backend(self, key):
        self.backends.setCurrentIndex(self.backends.findData(key))

    def _export(self):
        settings = self._case_settings()
        if settings is None:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, "导出同一组 FIR 测试输入", "fir-request.mat", "MAT 文件 (*.mat)"
        )
        if filename:
            try:
                Path(filename).write_bytes(matlab_request(benchmark_case(*settings), self.repeats.value()))
            except (OSError, ValueError) as error:
                self._failed(str(error))
            else:
                self.status.setText(f"已导出 {filename}")

    def _import(self):
        settings = self._case_settings()
        if settings is None:
            return
        filename, _ = QFileDialog.getOpenFileName(self, "导入匹配当前参数的 MATLAB 结果", "", "MAT 文件 (*.mat)")
        if filename:
            def compare():
                case = benchmark_case(*settings)
                return Comparison.check("matlab", case, load_matlab_file(filename, case))

            self.status.setText("正在检查 MAT 结果与请求编号…")
            self.jobs.start(compare)

    def _controls_enabled(self, busy):
        for widget in (self.backends, self.seconds, self.order, self.repeats, self.run_button,
                       self.config_button, self.export_button, self.import_button, self.source, self.formula_button):
            widget.setEnabled(not busy)

    def _set_cell(self, row, column, value):
        item = QTableWidgetItem(value)
        if column in (2, 3, 4):
            item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        item.setToolTip(value)
        self.table.setItem(row, column, item)

    def _completed(self, checked):
        row = [backend for _, backend in BACKENDS].index(checked.key)
        result = checked.result
        elapsed = "—" if result.elapsed_ms is None else f"{result.elapsed_ms:.3f}"
        result_values = (f"{result.device} · {result.algorithm}", f"{result.median_ms:.3f}",
                         elapsed, f"{checked.error:.3g}", "一致" if checked.matched else "偏差超出容差")
        for column, value in enumerate(result_values, 1):
            self._set_cell(row, column, value)
        self.table.selectRow(row)
        self.playing = checked
        self.replay_start = perf_counter()
        self.replay_indices = np.arange(min(len(result.y), 1024))
        self.time_values = (self.replay_indices - len(self.replay_indices) + 1) / checked.sample_rate
        self.plot.setXRange(self.time_values[0], 0, padding=0)
        if self.isVisible():
            self.clock.start()
        self.status.setText(
            f"{checked.shape[0]:,} 样本 × {checked.shape[1]} 声道，{checked.sample_rate:,} Hz。"
            f"纯计算取 {len(result.compute_ms)} 次中位数，"
            "总耗时含启动、批次处理及相应的数据传输。"
        )

    def _play_frame(self):
        checked = self.playing
        if checked is None:
            return
        frame = int((perf_counter() - self.replay_start) * checked.sample_rate)
        indices = (self.replay_indices + frame) % checked.shape[0]
        self.reference_line.setData(self.time_values, checked.reference[indices, 0])
        self.result_line.setData(self.time_values, checked.result.y[indices, 0])

    def showEvent(self, event):
        super().showEvent(event)
        if self.playing is not None:
            self.clock.start()

    def hideEvent(self, event):
        self.clock.stop()
        super().hideEvent(event)

    def _failed(self, error):
        self.status.setText(f"对比失败。{error}")
