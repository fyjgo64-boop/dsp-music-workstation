import ctypes
import sys
from math import ceil, sqrt

from PySide6.QtCore import QEasingCurve, QPoint, QRectF, QSize, QTimer, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap, QRegion
from PySide6.QtWidgets import (
    QApplication, QProgressBar, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from .ui import ACCENT, ACCENT_PALE, BORDER, CANVAS, INK


def system_reduces_motion():
    if sys.platform == "win32":
        animations_enabled = ctypes.c_int(1)
        get_client_area_animation = 0x1042
        if ctypes.windll.user32.SystemParametersInfoW(
            get_client_area_animation, 0, ctypes.byref(animations_enabled), 0
        ):
            return not bool(animations_enabled.value)
    return False


def motion_enabled(widget):
    return widget.isVisible() and not QApplication.instance().property("reduceMotion")


class _ScalarMotion:
    def __init__(self, owner, duration, curve):
        self.owner = owner
        self.value = 0.0
        self.target = 0.0
        self.animation = QVariantAnimation(owner)
        self.animation.setDuration(duration)
        self.animation.setEasingCurve(curve)
        self.animation.valueChanged.connect(self._update)

    def _update(self, value):
        self.value = float(value)
        self.owner.update()

    def move_to(self, target, *, immediate=False):
        if self.target == target and not immediate:
            return
        self.animation.stop()
        self.target = target
        if immediate or not motion_enabled(self.owner):
            self._update(target)
        else:
            self.animation.setStartValue(self.value)
            self.animation.setEndValue(target)
            self.animation.start()

    def finish(self):
        self.move_to(self.target, immediate=True)


def _blend(first, second, amount):
    a, b = QColor(first), QColor(second)
    return QColor.fromRgbF(
        a.redF() + (b.redF() - a.redF()) * amount,
        a.greenF() + (b.greenF() - a.greenF()) * amount,
        a.blueF() + (b.blueF() - a.blueF()) * amount,
        a.alphaF() + (b.alphaF() - a.alphaF()) * amount,
    )


_ICONS = {
    "lab": (((1, 11), (5, 11), (8, 4), (11, 17), (14, 7), (16, 11), (19, 11)),),
    "music": (((7, 15), (7, 4), (17, 2), (17, 13)), ((7, 7), (17, 5))),
    "compare": (((3, 17), (3, 10)), ((8, 17), (8, 5)), ((13, 17), (13, 8)), ((18, 17), (18, 3))),
    "fpga": (
        ((5, 5), (15, 5), (15, 15), (5, 15), (5, 5)),
        ((8, 2), (8, 5)), ((12, 2), (12, 5)), ((8, 15), (8, 18)), ((12, 15), (12, 18)),
        ((2, 8), (5, 8)), ((2, 12), (5, 12)), ((15, 8), (18, 8)), ((15, 12), (18, 12)),
    ),
}


def draw_glyph(painter, glyph, rect, color):
    painter.save()
    painter.translate(rect.topLeft())
    painter.scale(rect.width() / 20, rect.height() / 20)
    painter.setPen(QPen(QColor(color), 1.55, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for line in _ICONS[glyph]:
        path = QPainterPath()
        path.moveTo(*line[0])
        for point in line[1:]:
            path.lineTo(*point)
        painter.drawPath(path)
    if glyph == "music":
        painter.drawEllipse(QRectF(3, 13, 4, 4))
        painter.drawEllipse(QRectF(13, 11, 4, 4))
    painter.restore()


class BrandMark(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(36, 36)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(ACCENT))
        painter.drawRoundedRect(QRectF(self.rect()), 10, 10)
        draw_glyph(painter, "lab", QRectF(8, 8, 20, 20), "#ffffff")


class MotionButton(QPushButton):
    def __init__(self, text, *, primary=False, glyph=None, navigation=False):
        super().__init__(text)
        self.primary = primary
        self.glyph = glyph
        self.navigation = navigation
        self._keyboard_focus = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(42 if navigation else 34)
        self._hover = _ScalarMotion(self, 155, QEasingCurve.Type.OutCubic)
        self._press = _ScalarMotion(self, 105, QEasingCurve.Type.OutQuart)
        self.pressed.connect(lambda: self._press.move_to(1.0))
        self.released.connect(lambda: self._press.move_to(0.0))

    def sizeHint(self):
        if self.navigation:
            return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 55, 42)
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 28, 34)

    def minimumSizeHint(self):
        return self.sizeHint()

    def enterEvent(self, event):
        self._hover.move_to(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover.move_to(0.0)
        super().leaveEvent(event)

    def focusInEvent(self, event):
        self._keyboard_focus = event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.ShortcutFocusReason
        )
        super().focusInEvent(event)

    def finish_motion(self):
        self._hover.finish()
        self._press.finish()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        press = self._press.value if self.isEnabled() else 0
        bounds.adjust(press, press, -press, -press)
        active = self.isChecked()
        hover = self._hover.value
        if not self.isEnabled():
            fill, outline, text = "#edf1f6", "#e4eaf2", "#8796aa"
        elif self.navigation:
            idle = "#00e8eef8" if active else "#00dee8f6"
            fill = _blend(idle, "#65dce7f8", hover)
            outline, text = "transparent", ACCENT if active else INK
        elif self.primary:
            fill = _blend(ACCENT, "#356af0", hover)
            outline, text = fill, "#ffffff"
        elif active:
            fill = _blend(ACCENT_PALE, "#d5e4ff", hover)
            outline, text = "#c7d8ff", "#214ab6"
        else:
            fill = _blend("#f5f8fc", "#e7efff", hover)
            outline, text = BORDER, INK
        if press:
            fill = _blend(fill, "#183d90" if self.primary else "#aac3f6", press * 0.2)
        painter.setPen(QPen(QColor(outline), 1))
        painter.setBrush(QColor(fill))
        painter.drawRoundedRect(bounds, 10 if self.navigation else 8, 10 if self.navigation else 8)
        if self.hasFocus() and self._keyboard_focus:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#7295fc"), 1.5))
            painter.drawRoundedRect(bounds.adjusted(0.7, 0.7, -0.7, -0.7), 8, 8)
        label = QRectF(bounds)
        if self.navigation:
            draw_glyph(painter, self.glyph, QRectF(label.left() + 12, label.center().y() - 9, 18, 18), text)
            label.adjust(40, 0, -7, 0)
        painter.setPen(QColor(text))
        painter.setFont(self.font())
        alignment = Qt.AlignmentFlag.AlignVCenter | (
            Qt.AlignmentFlag.AlignLeft if self.navigation else Qt.AlignmentFlag.AlignHCenter
        )
        painter.drawText(label, alignment, self.text())


class NavigationIndicator(QWidget):
    def __init__(self):
        super().__init__()
        self.items = QVBoxLayout(self)
        self.items.setContentsMargins(0, 0, 0, 0)
        self.items.setSpacing(4)
        self.selected = None
        self._position = QRectF()
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(255)
        curve = QEasingCurve(QEasingCurve.Type.OutBack)
        curve.setOvershoot(0.48)
        self._animation.setEasingCurve(curve)
        self._animation.valueChanged.connect(self._move_indicator)

    def _move_indicator(self, rect):
        self._position = rect
        self.update()

    def select(self, button):
        self.selected = button
        end = QRectF(button.geometry()).adjusted(0, 1, 0, -1)
        self._animation.stop()
        if self._position.isEmpty() or not motion_enabled(self):
            self._move_indicator(end)
        else:
            self._animation.setStartValue(self._position)
            self._animation.setEndValue(end)
            self._animation.start()

    def finish_motion(self):
        self._animation.stop()
        if self.selected is not None:
            self._move_indicator(QRectF(self.selected.geometry()).adjusted(0, 1, 0, -1))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.items.activate()
        self.finish_motion()

    def paintEvent(self, event):
        if not self._position.isEmpty():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor("#c7d8fa"), 1))
            painter.setBrush(QColor(ACCENT_PALE))
            painter.drawRoundedRect(self._position.adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)


class _PageOverlay(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.frame = None
        self.incoming = None
        self.progress = 0.0
        self.direction = 1
        self.hide()

    def paintEvent(self, event):
        painter = QPainter(self)
        viewport = QRectF(self.rect())
        if self.incoming is not None:
            painter.drawPixmap(viewport, self.incoming, QRectF(self.incoming.rect()))
        elif self.frame is not None:
            painter.drawPixmap(viewport, self.frame, QRectF(self.frame.rect()))
            return
        else:
            painter.fillRect(viewport, QColor(CANVAS))
            return
        painter.setOpacity(1 - self.progress)
        moved = viewport.translated(-self.direction * 15 * self.progress, 0)
        painter.drawPixmap(moved, self.frame, QRectF(self.frame.rect()))


class PageDeck(QStackedWidget):
    transition_ms = 235
    snapshot_pixel_budget = 2_400_000

    def __init__(self):
        super().__init__()
        self.setObjectName("pageDeck")
        self._outgoing = _PageOverlay(self)
        self._capture = QTimer(self)
        self._capture.setSingleShot(True)
        self._capture.timeout.connect(self._start_transition)
        self._transition = QVariantAnimation(self)
        self._transition.setDuration(self.transition_ms)
        self._transition.setStartValue(0.0)
        self._transition.setEndValue(1.0)
        self._transition.setEasingCurve(QEasingCurve.Type.OutQuart)
        self._transition.valueChanged.connect(self._tick)
        self._transition.finished.connect(self.finish_motion)

    def switch_to(self, index):
        current = self.currentIndex()
        if index == current or not 0 <= index < self.count():
            return
        if current < 0 or self.size().isEmpty() or not motion_enabled(self):
            self.finish_motion()
            self.setCurrentIndex(index)
            return
        # Capture the composed view when a new selection interrupts a transition.
        current_view = self._outgoing if self._outgoing.isVisible() else self.currentWidget()
        frame = self._snapshot(current_view)
        self.finish_motion()
        self.setCurrentIndex(index)
        if frame.isNull():
            return
        self._outgoing.frame = frame
        self._outgoing.direction = 1 if index > current else -1
        self._outgoing.progress = 0.0
        self._outgoing.setGeometry(self.rect())
        self._outgoing.raise_()
        self._outgoing.show()
        # Let the new page lay out before capturing it. Only the opaque layer is painted per frame.
        self._capture.start(0)

    def _snapshot(self, widget):
        ratio = widget.devicePixelRatioF()
        width, height = widget.width(), widget.height()
        if not width or not height or ceil(width * ratio) * ceil(height * ratio) <= self.snapshot_pixel_budget:
            return widget.grab()
        # Render into the capped backing store directly on high-DPI displays.
        scale = sqrt(self.snapshot_pixel_budget / (width * height))
        frame = QPixmap(max(1, int(width * scale)), max(1, int(height * scale)))
        frame.fill(QColor(CANVAS))
        painter = QPainter(frame)
        painter.scale(frame.width() / width, frame.height() / height)
        widget.render(painter, QPoint(), QRegion(),
                      QWidget.RenderFlag.DrawWindowBackground | QWidget.RenderFlag.DrawChildren)
        painter.end()
        return frame

    def _start_transition(self):
        if self._outgoing.frame is None or not motion_enabled(self):
            self.finish_motion()
            return
        incoming = self._snapshot(self.currentWidget())
        if incoming.isNull():
            self.finish_motion()
            return
        self._outgoing.incoming = incoming
        self._transition.start()

    def _tick(self, value):
        self._outgoing.progress = float(value)
        self._outgoing.update()

    def finish_motion(self):
        self._capture.stop()
        self._transition.stop()
        self._outgoing.hide()
        self._outgoing.frame = None
        self._outgoing.incoming = None

    def resizeEvent(self, event):
        self.finish_motion()
        super().resizeEvent(event)

    def hideEvent(self, event):
        self.finish_motion()
        super().hideEvent(event)


class PlaybackProgress(QProgressBar):
    def __init__(self):
        super().__init__()
        self.setRange(0, 1000)
        self.setFixedHeight(7)
        self.setTextVisible(False)
        self.setAccessibleName("音频播放进度")
        self._fill = _ScalarMotion(self, 100, QEasingCurve.Type.OutCubic)

    def setValue(self, value):
        if value != self.value():
            snap = value < self.value()
            super().setValue(value)
            self._fill.move_to(value / self.maximum(), immediate=snap)

    def finish_motion(self):
        self._fill.finish()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        track = QRectF(self.rect())
        painter.setBrush(QColor("#e2eaf6"))
        painter.drawRoundedRect(track, 3.5, 3.5)
        if self._fill.value > 0:
            painter.setBrush(QColor(ACCENT))
            track.setWidth(track.width() * self._fill.value)
            painter.drawRoundedRect(track, 3.5, 3.5)
