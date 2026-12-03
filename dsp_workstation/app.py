from argparse import ArgumentParser
import os
from pathlib import Path
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QMainWindow,
    QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)
import pyqtgraph as pg

from .benchmark_page import BenchmarkPage
from .fpga_page import FpgaPage
from .lab_page import LabPage
from .music_page import MusicPage
from .ui import STYLESHEET


def default_config_path():
    configured = os.environ.get("DSP_MATLAB_SSH_CONFIG")
    if configured:
        return Path(configured).expanduser()
    directory = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    return directory / ".matlab-ssh.json"


class Workstation(QMainWindow):
    def __init__(self, config_path=None):
        super().__init__()
        self.setWindowTitle("DSP 音乐工作站")
        self.resize(1360, 850)
        self.setMinimumSize(1030, 735)
        self.lab = LabPage()
        self.music = MusicPage()
        self.benchmark = BenchmarkPage(config_path or default_config_path())
        self.fpga = FpgaPage()

        root = QWidget()
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(169)
        navigation = QVBoxLayout(sidebar)
        navigation.setContentsMargins(11, 19, 11, 14)
        navigation.setSpacing(7)
        brand = QLabel("DSP 音乐工作站")
        brand.setObjectName("appName")
        navigation.addWidget(brand)
        navigation.addSpacing(17)
        self.stack = QStackedWidget()
        self.navigation = QButtonGroup(self)
        self.navigation.setExclusive(True)
        for index, (label, page) in enumerate((
            ("基础 DSP 实验", self.lab), ("音乐音效", self.music),
            ("多后端对比", self.benchmark), ("FPGA 控制台", self.fpga),
        )):
            button = QPushButton(label)
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.navigation.addButton(button, index)
            navigation.addWidget(button)
            self.stack.addWidget(page)
        navigation.addStretch()
        self.navigation.idClicked.connect(self.stack.setCurrentIndex)
        self.navigation.button(0).setChecked(True)
        layout.addWidget(sidebar)
        layout.addWidget(self.stack, stretch=1)
        self.setCentralWidget(root)

    def closeEvent(self, event):
        if any(page.jobs.busy for page in (self.music, self.benchmark, self.fpga)):
            self.statusBar().showMessage("后台操作完成后即可关闭。", 7000)
            event.ignore()
            return
        self.music.close_audio()
        self.fpga.close_board()
        super().closeEvent(event)


def main(argv=None):
    parser = ArgumentParser(description="DSP 音乐工作站")
    parser.add_argument("--matlab-config", type=Path, help="本机 MATLAB SSH 配置 JSON")
    options, qt_options = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    app = QApplication([sys.argv[0], *qt_options])
    app.setApplicationName("DSP 音乐工作站")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyleSheet(STYLESHEET)
    pg.setConfigOptions(antialias=True)
    window = Workstation(options.matlab_config)
    window.show()
    return app.exec()
