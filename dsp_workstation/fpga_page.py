from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QWidget,
)

from .motion import MotionButton
from .uart import BAUD_RATE, BoardLink, Profile, ports
from .ui import JobRunner, page_layout, panel, status_label, toolbar


OBSERVATIONS = (
    ((100, 100), (100, 1024), (200, 1024), (1000, 1000), (2000, 4096)),
    ((50, 50), (50, 1024), (100, 1024), (500, 500), (1000, 4096)),
)


class FpgaPage(QWidget):
    realtime_requested = Signal()

    def __init__(self):
        super().__init__()
        self.link = None
        self.jobs = JobRunner(self)
        self.jobs.succeeded.connect(self._updated)
        self.jobs.failed.connect(self._failed)
        self.jobs.busy_changed.connect(self._controls)
        layout = page_layout(self, "FPGA 控制台",
                             "ACG720 参考固件 · J2 USB-UART 参数与状态回执")
        connection_bar, connection = toolbar()
        layout.addWidget(connection_bar)
        self.device = QComboBox()
        self.refresh_ports = MotionButton("扫描串口")
        self.refresh_ports.clicked.connect(self._scan_ports)
        self.connect_button = MotionButton("连接", primary=True)
        self.connect_button.clicked.connect(self._toggle)
        self.refresh_status = MotionButton("读取状态")
        self.refresh_status.clicked.connect(self._poll)
        self.realtime = MotionButton("HDMI1 实时仪器", primary=True)
        self.realtime.clicked.connect(self.realtime_requested.emit)
        connection.addWidget(self.device, stretch=1)
        for control in (self.refresh_ports, self.connect_button, self.refresh_status, self.realtime):
            connection.addWidget(control)
        self.link_status = status_label(f"{BAUD_RATE} baud　8N1")
        connection.addWidget(self.link_status, stretch=1)

        body = QHBoxLayout()
        body.setSpacing(12)
        layout.addLayout(body)
        config, config_layout = panel("板载实验参数")
        config.setMinimumWidth(315)
        form = QFormLayout()
        config_layout.addLayout(form)
        self.source = QComboBox()
        self.source.addItems(["板载数字信号", "外部 ADC"])
        self.rate = QComboBox()
        self.rate.addItems(["1000 Hz", "500 Hz"])
        self.rate.currentIndexChanged.connect(self._observation_options)
        self.tones = QComboBox()
        self.tones.addItems(["常规三音", "近频三音"])
        self.observation = QComboBox()
        self.window = QComboBox()
        self.window.addItems(["板载 Hamming", "板载矩形窗"])
        for name, widget in (("信号源", self.source), ("采样率", self.rate), ("板载频率组", self.tones),
                             ("实采与 FFT 档位", self.observation), ("FIR 窗", self.window)):
            form.addRow(name, widget)
        self.apply_button = MotionButton("下发参数", primary=True)
        self.apply_button.clicked.connect(self._apply)
        config_layout.addWidget(self.apply_button)
        config_layout.addStretch()
        body.addWidget(config)

        report, report_layout = panel("串口回执")
        self.stats = status_label("连接后读取一帧有效的状态。")
        self.tx = status_label("发送　—")
        self.rx = status_label("接收　—")
        for frame in (self.tx, self.rx):
            frame.setObjectName("monospace")
        for label in (self.stats, self.tx, self.rx):
            report_layout.addWidget(label)
        report_layout.addStretch()
        body.addWidget(report, stretch=1)

        self.status = status_label("可用模拟板验证命令、CRC16 和序号回执。")
        layout.addWidget(self.status)
        layout.addStretch()
        self._observation_options()
        self._scan_ports()
        self._controls(False)

    def _scan_ports(self):
        self.device.clear()
        self.device.addItem("ACG720 模拟板", None)
        for port, description in ports():
            self.device.addItem(f"{port} · {description}", port)

    def _observation_options(self):
        selection = max(0, self.observation.currentIndex())
        self.observation.clear()
        for n, fft_size in OBSERVATIONS[self.rate.currentIndex()]:
            self.observation.addItem(f"{n} 点实采 / {fft_size} 点 FFT")
        self.observation.setCurrentIndex(selection)

    def _toggle(self):
        if self.link is not None:
            self.close_board()
            self.link_status.setText(f"{BAUD_RATE} baud　8N1")
            self.status.setText("串口连接已关闭。")
            self._controls(False)
            return
        port = self.device.currentData()
        self.status.setText("正在读取状态帧并验证 CRC16…")
        self.jobs.start(lambda: BoardLink(port))

    def _poll(self):
        if self.link is not None:
            self.jobs.start(self.link.read_status)

    def _apply(self):
        if self.link is None:
            return
        profile = Profile(bool(self.source.currentIndex()), bool(self.rate.currentIndex()),
                          bool(self.tones.currentIndex()), self.observation.currentIndex(),
                          bool(self.window.currentIndex()))
        self.status.setText("正在下发参数并等待板卡确认…")
        self.jobs.start(lambda: self.link.configure(profile))

    def _updated(self, result):
        if isinstance(result, BoardLink):
            self.link = result
            state = self.link.status
        else:
            state = result
        profile = state.profile
        self.source.setCurrentIndex(int(profile.analog))
        self.rate.setCurrentIndex(int(profile.half_rate))
        self.tones.setCurrentIndex(int(profile.near_tones))
        self.observation.setCurrentIndex(profile.observation)
        self.window.setCurrentIndex(int(profile.rectangular))
        self.link_status.setText(f"{self.link.label} · {BAUD_RATE} 8N1")
        self.stats.setText(f"应答序号 {state.acknowledgment}　采集计数 {state.captures}　"
                           f"FIR 版本 {state.fir_revision}\n"
                           f"状态 0x{state.state:02X}　标志 0x{state.flags:02X}　"
                           f"窗类型 {'自定义' if state.custom_fir else self.window.currentText()}")
        self.tx.setText(f"发送　{self.link.last_tx.hex(' ').upper() or '—'}")
        self.rx.setText(f"接收　{state.frame.hex(' ').upper()}")
        self.status.setText("CRC16 校验通过，已收到有效状态帧。")
        self._controls(False)

    def _controls(self, busy):
        connected = self.link is not None
        self.connect_button.setText("断开" if connected else "连接")
        self.connect_button.primary = not connected
        self.connect_button.update()
        self.connect_button.setEnabled(not busy)
        self.device.setEnabled(not busy and not connected)
        self.refresh_ports.setEnabled(not busy and not connected)
        self.realtime.setEnabled(not busy)
        for button in (self.apply_button, self.refresh_status):
            button.setEnabled(not busy and connected)

    def _failed(self, message):
        self.status.setText(f"串口操作失败。{message}")

    def close_board(self):
        if self.link is not None:
            self.link.close()
            self.link = None
            self._controls(False)
