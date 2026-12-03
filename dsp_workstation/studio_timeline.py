from bisect import bisect_left, bisect_right
from dataclasses import replace
from math import ceil, floor
from pathlib import Path

from PySide6.QtCore import QLineF, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QAbstractScrollArea


TRACK_COLORS = ('#2769c7', '#0c887e', '#844dbe', '#b56d16', '#bd506e', '#527494')
ROW = 52
RULER = 34
HEADER = 154


class Timeline(QAbstractScrollArea):
    selected = Signal(str, str)
    seek = Signal(int)
    move_clip = Signal(str, str, object)
    note_editor = Signal()
    loop_region = Signal(int, int)
    dropped = Signal(object, int, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAccessibleName('多轨编曲时间线')
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(245)
        self.project = None
        self.pool = None
        self.selection = ('', '')
        self.intervals = {}
        self.position = 0
        self.drag = None
        self.ghost = None
        self.region = None
        self.snap = True
        self.pixels_per_second = 106.0
        self.horizontalScrollBar().valueChanged.connect(lambda _: self.viewport().update())
        self.verticalScrollBar().valueChanged.connect(lambda _: self.viewport().update())

    @property
    def scale(self):
        return self.pixels_per_second / self.project.rate if self.project is not None else 1

    def show_project(self, project, pool, selection):
        if self.project is not project:
            self.intervals = {
                track.id: ([clip.start for clip in track.clips], self._ends(track.clips))
                for track in project.tracks
            }
        self.project, self.pool, self.selection = project, pool, selection
        self._limits()
        self.viewport().update()

    @staticmethod
    def _ends(clips):
        endpoints = []
        for clip in clips:
            endpoints.append(max(endpoints[-1] if endpoints else 0, clip.end))
        return endpoints

    def _visible_clips(self, track, start, end):
        starts, ends = self.intervals[track.id]
        right = bisect_left(starts, end)
        left = bisect_right(ends, start, 0, right)
        return track.clips[left:right]

    def _limits(self):
        if self.project is None:
            return
        size = self.viewport().size()
        width = size.width() - HEADER
        height = size.height() - RULER
        horizon = max(self.project.end + self.project.rate * 4, self.project.loop[1], self.position)
        self.horizontalScrollBar().setRange(0, max(0, ceil(horizon * self.scale) - width + 80))
        self.horizontalScrollBar().setPageStep(max(0, width))
        self.verticalScrollBar().setRange(0, max(0, len(self.project.tracks) * ROW - height))
        self.verticalScrollBar().setPageStep(max(0, height))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._limits()

    def _x(self, frame):
        return HEADER + frame * self.scale - self.horizontalScrollBar().value()

    def _frame(self, x):
        return max(0, round((x - HEADER + self.horizontalScrollBar().value()) / self.scale))

    def _row(self, y):
        return (int(y) - RULER + self.verticalScrollBar().value()) // ROW

    def _snap(self, frame):
        if not self.snap:
            return max(0, frame)
        division = self.project.beat / 4
        return max(0, round(round(frame / division) * division))

    def playhead(self, frame, *, follow=False):
        if frame == self.position:
            return
        old = self._x(self.position)
        self.position = frame
        new = self._x(frame)
        if follow and (new >= self.viewport().width() - 25 or new < HEADER):
            self._limits()
            self.horizontalScrollBar().setValue(max(0, round(frame * self.scale) - 40))
            return
        for x in (old, new):
            if HEADER <= x < self.viewport().width():
                self.viewport().update(QRect(round(x) - 6, 0, 13, self.viewport().height()))

    def paintEvent(self, event):
        painter = QPainter(self.viewport())
        width, height = self.viewport().width(), self.viewport().height()
        painter.fillRect(event.rect(), QColor('#ffffff'))
        if self.project is None:
            return
        scroll_y = self.verticalScrollBar().value()
        first, last = self._frame(HEADER), self._frame(width)
        dirty = event.rect()
        dirty_first = self._frame(max(HEADER, dirty.left()))
        dirty_last = self._frame(dirty.right() + 1)
        row_start = max(0, (event.rect().top() - RULER + scroll_y) // ROW)
        row_end = min(len(self.project.tracks), (event.rect().bottom() - RULER + scroll_y) // ROW + 1)
        painter.setClipRect(QRect(0, RULER, width, max(0, height - RULER)))
        for row in range(row_start, row_end):
            track = self.project.tracks[row]
            y = RULER + row * ROW - scroll_y
            tint = QColor(TRACK_COLORS[row % len(TRACK_COLORS)])
            self._track(painter, track, row, y, width, tint)
        painter.save()
        painter.setClipRect(QRect(HEADER, RULER, max(0, width - HEADER), max(0, height - RULER)),
                            Qt.ClipOperation.IntersectClip)
        self._grid(painter, first, last, height, ruler=False)
        for row in range(row_start, row_end):
            track = self.project.tracks[row]
            y = RULER + row * ROW - scroll_y
            tint = QColor(TRACK_COLORS[row % len(TRACK_COLORS)])
            for clip in self._visible_clips(track, dirty_first, dirty_last):
                if self.ghost is None or clip.id != self.ghost[2].id:
                    self._clip(painter, clip, y, tint, clip.id == self.selection[1], dirty)
            self._automation(painter, track, y, width, first, last)
        if self.ghost is not None:
            _, index, clip = self.ghost
            self._clip(painter, clip, RULER + index * ROW - scroll_y,
                       QColor(TRACK_COLORS[index % len(TRACK_COLORS)]), True, dirty)
        painter.restore()
        painter.setClipping(False)
        painter.fillRect(0, 0, width, RULER, QColor('#edf2f8'))
        painter.setPen(QColor('#51637a'))
        painter.drawText(QRect(13, 0, HEADER - 16, RULER), Qt.AlignmentFlag.AlignVCenter, '轨道 / 小节')
        painter.save()
        painter.setClipRect(QRect(HEADER, 0, max(0, width - HEADER), height))
        self._grid(painter, first, last, height, ruler=True)
        for frame, name in self.project.markers:
            x = self._x(frame)
            if HEADER <= x < width:
                painter.setPen(QColor('#8a561c'))
                painter.drawText(QPointF(x + 5, RULER - 7), name)
        position = self._x(self.position)
        painter.setPen(QPen(QColor('#2858da'), 1.6))
        painter.drawLine(QPointF(position, 0), QPointF(position, height))
        painter.fillRect(QRectF(position - 3, 0, 6, 6), QColor('#2858da'))
        painter.restore()

    def _grid(self, painter, first, last, height, *, ruler):
        beat = self.project.beat
        beats = self.project.beats_per_bar
        bar_spacing = beat * beats * self.scale
        every = max(1, ceil(44 / bar_spacing))
        step = beat * beats * every if ruler else beat * (beats if beat * self.scale < 20 else 1)
        end = RULER if ruler else height
        for index in range(floor(first / step), ceil(last / step) + 1):
            x = self._x(index * step)
            painter.setPen(QColor('#dce5ef') if ruler else QColor('#e8eef5'))
            painter.drawLine(QPointF(x, 0 if ruler else RULER), QPointF(x, end))
            if ruler:
                painter.setPen(QColor('#52657d'))
                painter.drawText(QPointF(x + 5, 15), str(index * every + 1))
        if ruler and (self.project.looping or self.region):
            a, b = sorted(self.region or self.project.loop)
            start, size = self._x(a), max(1, (b - a) * self.scale)
            painter.fillRect(QRectF(start, 23, size, 8), QColor('#a6bcf5'))

    def _track(self, painter, track, row, y, width, tint):
        selected = track.id == self.selection[0]
        painter.fillRect(0, y, HEADER, ROW, QColor('#e6edf9' if selected else '#f4f7fb'))
        painter.fillRect(HEADER, y, width - HEADER, ROW, QColor('#fafbfd' if row % 2 else '#ffffff'))
        painter.fillRect(0, y + 8, 3, ROW - 16, tint)
        painter.setPen(QColor('#dce5ee'))
        painter.drawLine(0, y + ROW - 1, width, y + ROW - 1)
        painter.setPen(QColor('#17283e'))
        text = painter.fontMetrics().elidedText(track.name, Qt.TextElideMode.ElideRight, HEADER - 21)
        painter.drawText(QPointF(12, y + 24), text)
        kind = {'audio': '音频', 'midi': 'MIDI', 'bus': '总线'}[track.kind]
        flags = ' · '.join(label for label, value in (('静音', track.mute), ('独听', track.solo), ('录音', track.armed)) if value)
        painter.setPen(QColor('#576b84'))
        painter.drawText(QPointF(12, y + 43), f'{kind} · {flags}' if flags else kind)

    def _clip(self, painter, clip, y, tint, selected, dirty):
        x, width = self._x(clip.start), max(3, clip.length * self.scale)
        rect = QRectF(x + 1, y + 4, width - 2, ROW - 8)
        hue = QColor(tint)
        hue.setAlpha(57 if selected else 37)
        painter.setBrush(hue)
        painter.setPen(QPen(tint, 1.5 if selected else 0.7))
        painter.drawRoundedRect(rect, 6, 6)
        if width < 15:
            return
        painter.save()
        painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
        painter.setPen(tint.darker(135))
        room = max(1, int(min(width, self.viewport().width() - max(x, HEADER))) - 12)
        name = painter.fontMetrics().elidedText(clip.name, Qt.TextElideMode.ElideRight, room)
        painter.drawText(QPointF(max(x + 7, HEADER + 5), y + 19), name)
        if clip.asset:
            peaks = self.pool.peaks.get(clip.asset)
            if peaks is not None:
                step, lows, highs = peaks
                left = max(HEADER, int(x + 3), dirty.left())
                right = min(self.viewport().width(), int(x + width - 3), dirty.right() + 1)
                if right > left:
                    advance = max(1, ceil(step * self.scale))
                    lines = []
                    for px in range(left, right, advance):
                        index = min(len(lows) - 1, int((clip.offset + (px - x) / self.scale) / step))
                        lines.append(QLineF(QPointF(px, y + 36 - 13 * max(-1, min(1, highs[index]))),
                                            QPointF(px, y + 36 - 13 * max(-1, min(1, lows[index])))))
                    painter.drawLines(lines)
        else:
            for note in clip.notes:
                start = max(clip.offset, note.start)
                end = min(clip.offset + clip.length, note.start + note.length)
                if end > start:
                    note_y = y + 47 - (note.key % 24)
                    painter.drawLine(QPointF(x + (start - clip.offset) * self.scale, note_y),
                                     QPointF(x + (end - clip.offset) * self.scale, note_y))
        painter.restore()

    def _automation(self, painter, track, y, width, first, last):
        if not track.gain_points:
            return
        points = track.gain_points
        painter.setPen(QPen(QColor('#8a561c'), 1, Qt.PenStyle.DashLine))
        knots = [QPointF(max(HEADER, self._x(first)), y + 45 - max(0, min(23, (points[0][1] + 36) / 2)))]
        for frame, db in points:
            knots.append(QPointF(self._x(frame), y + 45 - max(0, min(23, (db + 36) / 2))))
        knots.append(QPointF(max(width, self._x(last)), knots[-1].y()))
        painter.drawPolyline(QPolygonF(knots))

    def mousePressEvent(self, event):
        if self.project is None or event.button() != Qt.MouseButton.LeftButton:
            return
        x, y = event.position().x(), event.position().y()
        if y < RULER and x >= HEADER:
            frame = self._snap(self._frame(x))
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.region = (frame, frame)
            else:
                self.seek.emit(frame)
            return
        index = self._row(y)
        if not 0 <= index < len(self.project.tracks):
            return
        track = self.project.tracks[index]
        frame = self._frame(x)
        clip = next((item for item in reversed(self._visible_clips(track, frame, frame + 1))
                     if item.start <= frame < item.end), None) if x >= HEADER else None
        self.selected.emit(track.id, clip.id if clip else '')
        if clip is None and x >= HEADER:
            self.seek.emit(self._snap(frame))
        elif clip is not None:
            self.seek.emit(frame)
            mode = 'head' if x - self._x(clip.start) <= 5 else 'tail' if self._x(clip.end) - x <= 5 else 'move'
            self.drag = (index, track, clip, frame, mode)

    def mouseMoveEvent(self, event):
        x, y = event.position().x(), event.position().y()
        frame = self._frame(x)
        if self.region is not None:
            self.region = self.region[0], self._snap(frame)
            self.viewport().update()
        elif self.drag is not None:
            index, track, clip, origin, mode = self.drag
            if abs(frame - origin) * self.scale < 3 and self.ghost is None:
                return
            destination = index
            if mode == 'move':
                frame = self._snap(clip.start + frame - origin)
                row = self._row(y)
                if 0 <= row < len(self.project.tracks) and self.project.tracks[row].kind == track.kind:
                    destination = row
                updated = replace(clip, start=frame)
            else:
                total = len(self.pool.assets[clip.asset]) if clip.asset else None
                start = self._snap(frame) if mode == 'head' else clip.start
                end = self._snap(frame) if mode == 'tail' else clip.end
                updated = clip.trimmed(start, end, total)
            self.ghost = (track.id, destination, updated)
            self.viewport().update()

    def mouseReleaseEvent(self, event):
        self.drag = None
        if self.ghost is not None:
            source, destination, clip = self.ghost
            self.ghost = None
            self.move_clip.emit(source, self.project.tracks[destination].id, clip)
            self.viewport().update()
        if self.region is not None:
            start, end = sorted(self.region)
            self.region = None
            if end > start:
                self.loop_region.emit(start, end)
            self.viewport().update()

    def mouseDoubleClickEvent(self, event):
        self.mousePressEvent(event)
        if self.selection[1]:
            self.note_editor.emit()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            x = max(HEADER, event.position().x())
            frame = self._frame(x)
            self.pixels_per_second = max(15, min(2400, self.pixels_per_second * (1.18 ** (event.angleDelta().y() / 120))))
            self._limits()
            self.horizontalScrollBar().setValue(round(HEADER + frame * self.scale - x))
            self.viewport().update()
            event.accept()
        elif event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - event.angleDelta().y())
            event.accept()
        else:
            super().wheelEvent(event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            row = self._row(event.position().y())
            track = self.project.tracks[row].id if 0 <= row < len(self.project.tracks) else ''
            self.dropped.emit(paths, self._snap(self._frame(event.position().x())), track)
            event.acceptProposedAction()
