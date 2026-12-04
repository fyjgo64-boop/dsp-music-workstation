from argparse import ArgumentParser
import os
from pathlib import Path
import sys

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QFont, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QMainWindow, QScrollArea, QVBoxLayout, QWidget,
)
import pyqtgraph as pg

from .benchmark_page import BenchmarkPage
from .console_page import ConsolePage
from .fpga_page import FpgaPage
from .lab_page import LabPage
from .matlab_local import LocalMatlab, installed_matlab, scripts_directory
from .motion import (
    BrandMark, MotionButton, NavigationIndicator, PageDeck, PlaybackProgress,
    system_reduces_motion,
)
from .music_page import MusicPage
from .processing import BACKEND_LABELS, ProcessingRoute
from .scope_page import ScopePage
from .studio_page import StudioPage
from .ui import STYLESHEET


WORKSTATION_ICON = Path(__file__).with_name("assets") / "workstation.ico"


def default_config_path():
    configured = os.environ.get("DSP_MATLAB_SSH_CONFIG")
    if configured:
        return Path(configured).expanduser()
    directory = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    return directory / ".matlab-ssh.json"


class Workstation(QMainWindow):
    def __init__(self, config_path=None, backend=None):
        super().__init__()
        self.setWindowTitle("DSP 音乐工作站")
        self.setWindowIcon(QIcon(str(WORKSTATION_ICON)))
        self.resize(1440, 870)
        self.setMinimumSize(1000, 680)
        self._settings = QSettings("DSPWorkstation", "Desktop")
        reduced = self._settings.value("appearance/reduceMotion", system_reduces_motion(), type=bool)
        QApplication.instance().setProperty("reduceMotion", reduced)
        executable = self._settings.value('backend/matlabExecutable', '', type=str)
        executable = Path(executable) if executable else installed_matlab()
        matlab = LocalMatlab(executable, scripts_directory()) if executable is not None else None
        self.routes = {key: ProcessingRoute(key, matlab=matlab if key == 'matlab-local' else None)
                       for key, _ in BACKEND_LABELS}
        self.retired_routes = []
        default = 'matlab-local' if matlab is not None else 'cpp'
        selected = backend or self._settings.value('backend/selected', default, type=str)
        self.active_route = self.routes.get(selected, self.routes[default])
        self.lab = LabPage(self.processing)
        self.music = MusicPage(self.processing)
        self.benchmark = BenchmarkPage(config_path or default_config_path(), routes=self.routes)
        self.fpga = FpgaPage()
        self.scope = ScopePage(lambda: self.routes['matlab-local'].matlab)
        self.studio = StudioPage(self.processing)
        self.console = ConsolePage(self.processing)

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
        brand_row.addWidget(BrandMark(self.windowIcon()))
        brand = QLabel("DSP 音乐工作站")
        brand.setObjectName("appName")
        brand_row.addWidget(brand, stretch=1)
        navigation.addLayout(brand_row)
        navigation.addWidget(QLabel('计算后端'))
        self.backend_selector = QComboBox()
        self.backend_selector.setAccessibleName('全局计算后端')
        for key, label in BACKEND_LABELS:
            self.backend_selector.addItem(label, key)
        navigation.addWidget(self.backend_selector)
        self.matlab_settings = MotionButton('本机 MATLAB 路径…')
        self.matlab_settings.clicked.connect(self._choose_matlab)
        navigation.addWidget(self.matlab_settings)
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
        self.backend_selector.setCurrentIndex(self.backend_selector.findData(self.active_route.kind))
        self._apply_backend()
        self.backend_selector.currentIndexChanged.connect(self._apply_backend)
        self.scope.backend.currentIndexChanged.connect(self._scope_backend_changed)
        self.scope.port.currentIndexChanged.connect(self._fpga_port_changed)
        self._fpga_port_changed()

    def processing(self):
        return self.active_route

    def _scope_backend_changed(self):
        self.backend_selector.setCurrentIndex(self.backend_selector.findData(self.scope.backend.currentData()))

    def _fpga_port_changed(self):
        port = self.scope.port.currentData()
        old = self.routes['fpga']
        if port and old.fpga_port != port:
            self.retired_routes.append(old)
            route = self.routes['fpga'] = ProcessingRoute('fpga', fpga_port=port)
            if self.active_route is old:
                self.active_route = route

    def _apply_backend(self):
        key = self.backend_selector.currentData()
        self.active_route = self.routes[key]
        self.matlab_settings.setVisible(key == 'matlab-local')
        self._settings.setValue('backend/selected', key)
        self.scope.select_backend(key)
        self.benchmark.choose_backend(key)
        self.lab.refresh()

    def _choose_matlab(self):
        old = self.routes['matlab-local']
        start = str(old.matlab.executable) if old.matlab else ''
        filename, _ = QFileDialog.getOpenFileName(self, '选择本机安装的 MATLAB', start, 'MATLAB (matlab.exe)')
        if filename:
            self.retired_routes.append(old)
            local = LocalMatlab(Path(filename), scripts_directory())
            self.routes['matlab-local'] = ProcessingRoute('matlab-local', matlab=local)
            self._settings.setValue('backend/matlabExecutable', filename)
            if self.scope.backend.currentData() == 'matlab-local':
                self.scope.close_stream()
            self._apply_backend()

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
        for route in (*self.routes.values(), *self.retired_routes):
            route.close()
        self.fpga.close_board()
        super().closeEvent(event)


def main(argv=None):
    parser = ArgumentParser(description="DSP 音乐工作站")
    parser.add_argument("--matlab-config", type=Path, help="本机 MATLAB SSH 配置 JSON")
    parser.add_argument("--backend", choices=[key for key, _ in BACKEND_LABELS], help="初始计算后端")
    parser.add_argument("--verify-backend", type=Path, help="运行后端验收并写入 JSON 报告")
    options, qt_options = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    if options.verify_backend:
        from .backend_check import check_backend
        return check_backend(options.backend or 'matlab-local', options.verify_backend)
    app = QApplication([sys.argv[0], *qt_options])
    app.setApplicationName("DSP 音乐工作站")
    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["Segoe UI Variable Text", "Microsoft YaHei UI", "Segoe UI"])
    font.setPointSize(10)
    app.setFont(font)
    app.setStyleSheet(STYLESHEET)
    pg.setConfigOptions(antialias=True, useOpenGL=False)
    window = Workstation(options.matlab_config, options.backend)
    window.show()
    return app.exec()
