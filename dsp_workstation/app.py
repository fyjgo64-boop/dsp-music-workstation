from argparse import ArgumentParser
import os
from pathlib import Path
import sys

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QFrame, QHBoxLayout, QLabel,
    QMainWindow, QScrollArea, QVBoxLayout, QWidget,
)
import pyqtgraph as pg

from .benchmark_page import BenchmarkPage
from .console_page import ConsolePage
from .fpga_page import FpgaPage
from .lab_page import LabPage
from .motion import (
    BrandMark, MotionButton, NavigationIndicator, PageDeck, PlaybackProgress,
    system_reduces_motion,
)
from .music_page import MusicPage
from .scope_page import ScopePage
from .studio_page import StudioPage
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
        self.resize(1440, 870)
        self.setMinimumSize(1000, 680)
        self._settings = QSettings("DSPWorkstation", "Desktop")
        reduced = self._settings.value("appearance/reduceMotion", system_reduces_motion(), type=bool)
        QApplication.instance().setProperty("reduceMotion", reduced)
        self.lab = LabPage()
        self.music = MusicPage()
        self.benchmark = BenchmarkPage(config_path or default_config_path())
        self.fpga = FpgaPage()
        self.scope = ScopePage(lambda: self.benchmark.endpoint)
        self.studio = StudioPage()
        self.console = ConsolePage()

        root = QWidget()
        root.setObjectName("workstation")
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(195)
        navigation = QVBoxLayout(sidebar)
        navigation.setContentsMargins(13, 20, 13, 15)
        navigation.setSpacing(10)
        brand_row = QHBoxLayout()
        brand_row.setSpacing(8)
        brand_row.addWidget(BrandMark())
        brand = QLabel("DSP 音乐工作站")
        brand.setObjectName("appName")
        brand_row.addWidget(brand, stretch=1)
        navigation.addLayout(brand_row)
        navigation.addSpacing(12)
        self.indicator = NavigationIndicator()
        navigation.addWidget(self.indicator)
        self.stack = PageDeck()
        self.navigation = QButtonGroup(self)
        self.navigation.setExclusive(True)
        pages = (("数字调音台", "music", self.console), ("音乐工作室", "music", self.studio), ("实时仪器", "lab", self.scope),
                 ("DSP 实验", "lab", self.lab), ("分频试听", "music", self.music),
                 ("多后端对比", "compare", self.benchmark), ("FPGA 控制台", "fpga", self.fpga))
        for index, (label, glyph, page) in enumerate(pages):
            button = MotionButton(label, glyph=glyph, navigation=True)
            button.setCheckable(True)
            button.setToolTip(f"{label} · Ctrl+{index + 1}")
            self.navigation.addButton(button, index)
            self.indicator.items.addWidget(button)
            scroll = QScrollArea()
            scroll.setObjectName("pageScroll")
            scroll.viewport().setObjectName("pageViewport")
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setAlignment(Qt.AlignmentFlag.AlignTop)
            scroll.setWidget(page)
            self.stack.addWidget(scroll)
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self)
            shortcut.activated.connect(button.click)
        self.fpga.realtime_requested.connect(self._open_fpga_scope)
        navigation.addStretch()
        rule = QFrame()
        rule.setObjectName("rule")
        rule.setFixedHeight(1)
        navigation.addWidget(rule)
        self.reduce_motion = QCheckBox("减弱动态效果")
        self.reduce_motion.setChecked(reduced)
        self.reduce_motion.setToolTip("缩短视觉反馈并关闭页面过渡")
        self.reduce_motion.toggled.connect(self._set_reduced_motion)
        navigation.addWidget(self.reduce_motion)
        self.navigation.idClicked.connect(self.stack.switch_to)
        self.stack.currentChanged.connect(self._update_selection)
        self._update_selection(0)
        layout.addWidget(sidebar)
        layout.addWidget(self.stack, stretch=1)
        self.setCentralWidget(root)

    def _open_fpga_scope(self):
        self.fpga.close_board()
        self.scope.board_mode()
        self.stack.switch_to(2)

    def _update_selection(self, index):
        button = self.navigation.button(index)
        if button is not None:
            button.setChecked(True)
            self.indicator.select(button)

    def _set_reduced_motion(self, reduced):
        self._settings.setValue("appearance/reduceMotion", reduced)
        QApplication.instance().setProperty("reduceMotion", reduced)
        if reduced:
            self.stack.finish_motion()
            self.indicator.finish_motion()
            for widget_type in (MotionButton, PlaybackProgress):
                for widget in self.findChildren(widget_type):
                    widget.finish_motion()

    def closeEvent(self, event):
        if any(page.jobs.busy for page in (self.console, self.music, self.benchmark, self.fpga, self.studio)):
            self.statusBar().showMessage("后台操作完成后即可关闭。", 7000)
            event.ignore()
            return
        try:
            self.studio.close_studio()
        except (OSError, RuntimeError) as error:
            self.statusBar().showMessage(f"关闭工作室时发生错误。{error}", 10000)
            event.ignore()
            return
        self.scope.close_stream()
        self.console.close_audio()
        self.music.close_audio()
        self.fpga.close_board()
        super().closeEvent(event)


def main(argv=None):
    parser = ArgumentParser(description="DSP 音乐工作站")
    parser.add_argument("--matlab-config", type=Path, help="本机 MATLAB SSH 配置 JSON")
    options, qt_options = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    app = QApplication([sys.argv[0], *qt_options])
    app.setApplicationName("DSP 音乐工作站")
    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["Segoe UI Variable Text", "Microsoft YaHei UI", "Segoe UI"])
    font.setPointSize(10)
    app.setFont(font)
    app.setStyleSheet(STYLESHEET)
    pg.setConfigOptions(antialias=True, useOpenGL=False)
    window = Workstation(options.matlab_config)
    window.show()
    return app.exec()
