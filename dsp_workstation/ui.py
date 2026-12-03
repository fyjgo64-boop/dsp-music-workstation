from traceback import format_exc

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QDoubleSpinBox, QFrame, QHBoxLayout, QLabel, QSizePolicy, QSpinBox, QVBoxLayout,
)
import pyqtgraph as pg


CANVAS = "#eef2f7"
PAPER = "#ffffff"
INK = "#19283d"
MUTED = "#53657d"
BORDER = "#dce4ef"
ACCENT = "#2858da"
ACCENT_PALE = "#dfe9ff"
CYAN = "#087d73"
VIOLET = "#7451c4"
GOLD = "#aa640c"
BLUE = ACCENT

STYLESHEET = """
QWidget { color: #19283d; font-size: 13px; }
QWidget#workstation, QWidget#pageViewport, QStackedWidget#pageDeck, QDialog { background: #eef2f7; }
QLabel { background: transparent; }
QFrame#sidebar {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #f6f8fc, stop:1 #e9eef6);
    border-right: 1px solid #d8e2ef;
}
QFrame#surface { background: #ffffff; border: 1px solid #dce4ef; border-radius: 14px; }
QFrame#toolbar { background: #ffffff; border: 1px solid #dce4ef; border-radius: 13px; }
QFrame#rule { background: #d9e2ee; border: 0; }
QLabel#appName { font-size: 16px; font-weight: 700; }
QLabel#pageTitle { font-size: 29px; font-weight: 700; }
QLabel#sectionTitle { font-size: 14px; font-weight: 700; }
QLabel#detail, QLabel#status { color: #53657d; }
QLabel#trackName { font-size: 14px; font-weight: 700; color: #19283d; }
QLabel#monospace { color: #294266; font-family: "Consolas"; font-size: 12px; }
QLabel#number { color: #294266; font-family: "Consolas"; }
QPushButton {
    background: #f4f7fb; border: 1px solid #dce4ef; border-radius: 8px;
    padding: 6px 12px; min-height: 20px;
}
QPushButton:hover { background: #e8eef9; }
QPushButton:pressed, QPushButton:checked { background: #dfe9ff; color: #214ab9; }
QPushButton:disabled { color: #8794a7; background: #eef2f7; border-color: #e4eaf2; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: #f6f8fb; border: 1px solid #dce4ef; border-radius: 7px;
    padding: 4px 7px; min-height: 22px; selection-background-color: #2858da;
}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover { border-color: #bbc9dd; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { border-color: #4e74da; background: #fff; }
QComboBox QAbstractItemView { background: #ffffff; selection-background-color: #dfe9ff; selection-color: #19283d; }
QCheckBox { spacing: 7px; }
QSlider::groove:horizontal { height: 4px; border-radius: 2px; background: #dbe4f1; }
QSlider::handle:horizontal { background: #ffffff; border: 1px solid #b6c6dd; width: 15px; margin: -6px 0; border-radius: 8px; }
QSlider::handle:horizontal:hover, QSlider::handle:horizontal:pressed { border-color: #2858da; }
QSlider::sub-page:horizontal { background: #6184e9; border-radius: 2px; }
QSlider::groove:vertical { width: 4px; border-radius: 2px; background: #dbe4f1; }
QSlider::handle:vertical { height: 13px; margin: 0 -5px; border-radius: 5px;
                          background: #fff; border: 1px solid #b6c6dd; }
QProgressBar#studioMeter { background: #e3ecf7; border: 0; border-radius: 3px; }
QProgressBar#studioMeter::chunk { background: #188671; border-radius: 2px; }
QAbstractScrollArea#studioTimeline { background: #fff; border: 1px solid #d2ddec; border-radius: 10px; }
QTabWidget::pane { border: 1px solid #dce4ef; border-radius: 9px; background: #f8fafd; }
QTabBar::tab { background: #e9eff8; color: #425873; padding: 7px 12px; border-radius: 6px; margin-right: 4px; }
QTabBar::tab:selected { background: #dfe9ff; color: #214ab9; font-weight: 650; }
QTableWidget { background: #ffffff; alternate-background-color: #f5f8fd; gridline-color: #e7edf6; border: 0; }
QTableWidget::item { padding: 4px 7px; }
QTableWidget::item:selected { background: #e3edff; color: #1d3a78; }
QHeaderView::section { background: #edf2fa; color: #405575; border: 0; padding: 8px 9px; font-weight: 600; }
QScrollArea#pageScroll { border: 0; background: #eef2f7; }
QScrollBar:vertical { width: 10px; margin: 4px 2px; background: transparent; }
QScrollBar::handle:vertical { background: #c6d2e3; min-height: 34px; border-radius: 3px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QToolTip { color: #19283d; background: #fff; border: 1px solid #cbd7e8; padding: 4px; }
QStatusBar { color: #53657d; background: #eef2f7; border-top: 1px solid #dce4ef; }
"""


def page_layout(owner, title, detail):
    owner.setObjectName("pageViewport")
    layout = QVBoxLayout(owner)
    layout.setContentsMargins(24, 20, 24, 18)
    layout.setSpacing(11)
    header = QVBoxLayout()
    header.setSpacing(4)
    heading = QLabel(title)
    heading.setObjectName("pageTitle")
    header.addWidget(heading)
    context = QLabel(detail)
    context.setObjectName("detail")
    context.setWordWrap(True)
    header.addWidget(context)
    layout.addLayout(header)
    return layout


def panel(title, *, horizontal=False):
    box = QFrame()
    box.setObjectName("surface")
    frame = QVBoxLayout(box)
    frame.setContentsMargins(13, 11, 13, 12)
    frame.setSpacing(8)
    if title:
        heading = QLabel(title)
        heading.setObjectName("sectionTitle")
        frame.addWidget(heading)
    layout = QHBoxLayout() if horizontal else QVBoxLayout()
    layout.setSpacing(7)
    frame.addLayout(layout, stretch=1)
    return box, layout


def toolbar():
    bar = QFrame()
    bar.setObjectName("toolbar")
    layout = QHBoxLayout(bar)
    layout.setContentsMargins(8, 6, 8, 6)
    layout.setSpacing(6)
    return bar, layout


def status_label(text=""):
    label = QLabel(text)
    label.setObjectName("status")
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def integer(minimum, maximum, value, *, step=1, suffix=""):
    widget = QSpinBox()
    widget.setRange(minimum, maximum)
    widget.setSingleStep(step)
    widget.setValue(value)
    widget.setSuffix(suffix)
    return widget


def decimal(minimum, maximum, value, *, step=1.0, digits=1, suffix=""):
    widget = QDoubleSpinBox()
    widget.setDecimals(digits)
    widget.setRange(minimum, maximum)
    widget.setSingleStep(step)
    widget.setValue(value)
    widget.setSuffix(suffix)
    return widget


def chart(title, x_label, x_units, y_label, y_units=None, *, legend=False):
    plot = pg.PlotWidget(background=PAPER)
    plot.setStyleSheet("QGraphicsView { border: 1px solid #dce4ef; border-radius: 12px; }")
    plot.setAccessibleName(title)
    plot.setMinimumHeight(155)
    plot.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
    plot.getPlotItem().layout.setContentsMargins(9, 6, 11, 6)
    plot.setTitle(title, color=INK, size="10pt")
    plot.setLabel("bottom", x_label, units=x_units, color=MUTED)
    plot.setLabel("left", y_label, units=y_units, color=MUTED)
    plot.showGrid(x=True, y=True, alpha=0.15)
    plot.hideButtons()
    for edge in ("bottom", "left"):
        axis = plot.getAxis(edge)
        axis.setPen("#b2bfd2")
        axis.setTextPen(MUTED)
    if y_units is None:
        plot.getAxis("left").enableAutoSIPrefix(False)
    if legend:
        box = plot.addLegend(offset=(-7, 9), labelTextColor=INK, labelTextSize="8.5pt")
        box.setBrush((255, 255, 255, 234))
        box.setPen(BORDER)
    return plot


def curve(plot, color, name=None, *, dashed=False, live=False):
    style = Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine
    return plot.plot(name=name, antialias=not live, pen=pg.mkPen(color, width=1 if live else 1.7, style=style))


class _Result(QObject):
    ready = Signal(object, object)


class _Task(QRunnable):
    def __init__(self, action):
        super().__init__()
        self.action = action
        self.result = _Result()

    @Slot()
    def run(self):
        try:
            data = self.action()
        except Exception as error:
            self.result.ready.emit(None, (str(error) or type(error).__name__, format_exc()))
        else:
            self.result.ready.emit(data, None)


class JobRunner(QObject):
    succeeded = Signal(object)
    failed = Signal(str)
    busy_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._task = None
        self.traceback = ""

    @property
    def busy(self):
        return self._task is not None

    def start(self, action):
        if self.busy:
            return False
        self._task = _Task(action)
        self._task.result.ready.connect(self._complete, Qt.ConnectionType.QueuedConnection)
        self.busy_changed.emit(True)
        QThreadPool.globalInstance().start(self._task)
        return True

    @Slot(object, object)
    def _complete(self, value, failure):
        self._task = None
        self.busy_changed.emit(False)
        if failure is None:
            self.succeeded.emit(value)
        else:
            message, self.traceback = failure
            self.failed.emit(message)
