from traceback import format_exc

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QDoubleSpinBox, QFrame, QGroupBox, QHBoxLayout, QLabel, QSpinBox, QVBoxLayout,
)
import pyqtgraph as pg


CYAN = "#42dbc4"
VIOLET = "#b39bff"
GOLD = "#f0ba69"
BLUE = "#6badff"
MUTED = "#a4b1c5"

STYLESHEET = """
QWidget { color: #ebf1f8; background: #161d2b; font-size: 13px; }
QLabel { background: transparent; }
QFrame#sidebar { background: #101622; border-right: 1px solid #29384b; }
QLabel#appName { font-size: 18px; font-weight: 650; color: #ebf1f8; }
QLabel#pageTitle { font-size: 25px; font-weight: 650; }
QLabel#detail { color: #a4b1c5; }
QLabel#status { color: #a9b9cd; }
QGroupBox {
    border: 1px solid #2f3c51;
    border-radius: 9px;
    margin-top: 12px;
    padding: 7px;
    font-weight: 600;
}
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; }
QPushButton {
    background: #27344a;
    border: 1px solid #374862;
    border-radius: 6px;
    padding: 6px 12px;
    min-height: 21px;
}
QPushButton:hover { background: #32445d; }
QPushButton:pressed { background: #1d2a3d; }
QPushButton:checked { background: #254c50; border-color: #4d9391; }
QPushButton:disabled { color: #67788d; background: #202a3a; border-color: #2b3648; }
QPushButton#action { background: #42dbc4; border-color: #42dbc4; color: #102024; font-weight: 700; }
QPushButton#action:hover { background: #70ebd7; }
QPushButton#action:disabled { color: #67788d; background: #202a3a; border-color: #2b3648; }
QPushButton#navButton { text-align: left; background: transparent; border-color: transparent; padding: 9px 10px; }
QPushButton#navButton:hover { background: #233043; }
QPushButton#navButton:checked { background: #1c3c43; color: #80eee0; border-color: #356066; font-weight: 700; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: #111824; border: 1px solid #374862; border-radius: 5px;
    padding: 4px 6px; min-height: 20px; selection-background-color: #2c7776;
}
QComboBox QAbstractItemView { background: #182334; selection-background-color: #285054; }
QCheckBox { spacing: 6px; }
QSlider::groove:horizontal { height: 4px; border-radius: 2px; background: #354259; }
QSlider::handle:horizontal { background: #53dfcb; width: 15px; margin: -6px 0; border-radius: 7px; }
QSlider::sub-page:horizontal { background: #4ab4aa; border-radius: 2px; }
QTableWidget { background: #111824; alternate-background-color: #162031; gridline-color: #2c394c; border: 1px solid #2f3c51; }
QTableWidget::item:selected { background: #245157; color: #edf9f8; }
QHeaderView::section { background: #223049; color: #d7e5f5; border: 0; padding: 7px 8px; }
QToolTip { color: #edf5fc; background: #202f43; border: 1px solid #485a71; }
QStatusBar { color: #a4b1c5; border-top: 1px solid #29384b; }
"""


def page_layout(owner, title, detail):
    layout = QVBoxLayout(owner)
    layout.setContentsMargins(18, 15, 18, 14)
    layout.setSpacing(9)
    heading = QLabel(title)
    heading.setObjectName("pageTitle")
    layout.addWidget(heading)
    context = QLabel(detail)
    context.setObjectName("detail")
    context.setWordWrap(True)
    layout.addWidget(context)
    return layout


def panel(title, *, horizontal=False):
    box = QGroupBox(title)
    layout = QHBoxLayout(box) if horizontal else QVBoxLayout(box)
    layout.setContentsMargins(9, 10, 9, 8)
    layout.setSpacing(8)
    return box, layout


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
    plot = pg.PlotWidget(background="#101724")
    plot.setFrameShape(QFrame.Shape.StyledPanel)
    plot.setMinimumHeight(142)
    plot.setTitle(title, color="#e7eef8", size="10pt")
    plot.setLabel("bottom", x_label, units=x_units, color=MUTED)
    plot.setLabel("left", y_label, units=y_units, color=MUTED)
    plot.showGrid(x=True, y=True, alpha=0.21)
    plot.hideButtons()
    for edge in ("bottom", "left"):
        axis = plot.getAxis(edge)
        axis.setPen("#435269")
        axis.setTextPen(MUTED)
    if legend:
        box = plot.addLegend(offset=(-9, 12), labelTextColor="#dae6f5", labelTextSize="9pt")
        box.setBrush("#192338")
        box.setPen("#303c51")
    return plot


def curve(plot, color, name=None, *, dashed=False):
    style = Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine
    return plot.plot(name=name, pen=pg.mkPen(color, width=1.7, style=style))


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
