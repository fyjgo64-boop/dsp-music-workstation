from dataclasses import replace
from math import ceil
from pathlib import Path

from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QListWidget, QScrollArea, QVBoxLayout, QWidget,
)

from .motion import MotionButton
from .studio_midi import quantize
from .studio_mix import FX
from .studio_model import Effect, Note
from .ui import decimal, integer, status_label


def buttons(dialog, layout):
    actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    actions.button(QDialogButtonBox.StandardButton.Ok).setText('应用')
    actions.button(QDialogButtonBox.StandardButton.Cancel).setText('取消')
    actions.accepted.connect(dialog.accept)
    actions.rejected.connect(dialog.reject)
    layout.addWidget(actions)


class EffectEditor(QDialog):
    def __init__(self, effects, parent):
        super().__init__(parent)
        self.setWindowTitle('插入效果链')
        self.resize(510, 415)
        self.effects = list(effects)
        layout = QVBoxLayout(self)
        toolbar = QHBoxLayout()
        available = QComboBox()
        for key, (name, _) in FX.items():
            available.addItem(name, key)
        add = MotionButton('插入')
        add.clicked.connect(lambda: self._add(Effect(available.currentData())))
        vst = MotionButton('载入 VST3')
        vst.clicked.connect(self._vst)
        for control in (available, add, vst):
            toolbar.addWidget(control)
        layout.addLayout(toolbar)
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._edit)
        layout.addWidget(self.list)
        row = QHBoxLayout()
        for label, handler in (('上移', lambda: self._reorder(-1)), ('下移', lambda: self._reorder(1)),
                               ('移除', self._remove)):
            button = MotionButton(label)
            button.clicked.connect(handler)
            row.addWidget(button)
        layout.addLayout(row)
        self.form = QFormLayout()
        layout.addLayout(self.form)
        buttons(self, layout)
        self._list(0)

    def _list(self, index):
        self.list.blockSignals(True)
        self.list.clear()
        for effect in self.effects:
            caption = Path(effect.path).stem if effect.kind == 'VST3' else FX[effect.kind][0]
            self.list.addItem(caption + (' · 已旁通' if not effect.enabled else ''))
        self.list.setCurrentRow(min(index, len(self.effects) - 1))
        self.list.blockSignals(False)
        self._edit(self.list.currentRow())

    def _add(self, effect):
        self.effects.append(effect)
        self._list(len(self.effects) - 1)

    def _vst(self):
        filename, _ = QFileDialog.getOpenFileName(self, '选择本机安装的 VST3', '', 'VST3 (*.vst3)')
        if not filename:
            folder = QFileDialog.getExistingDirectory(self, '选择 VST3 插件目录')
            if folder.lower().endswith('.vst3'):
                filename = folder
        if filename:
            self._add(Effect('VST3', path=filename))

    def _remove(self):
        index = self.list.currentRow()
        if index >= 0:
            del self.effects[index]
            self._list(index)

    def _reorder(self, step):
        index = self.list.currentRow()
        other = index + step
        if 0 <= index < len(self.effects) and 0 <= other < len(self.effects):
            self.effects[index], self.effects[other] = self.effects[other], self.effects[index]
            self._list(other)

    def _edit(self, index):
        while self.form.rowCount():
            self.form.removeRow(0)
        if index < 0:
            return
        effect = self.effects[index]
        enabled = QCheckBox('已启用')
        enabled.setChecked(effect.enabled)
        enabled.toggled.connect(lambda active: self._enable(index, active))
        self.form.addRow(enabled)
        if effect.kind == 'VST3':
            self.form.addRow(status_label(effect.path))
            return
        controls = dict(effect.controls)
        for key, label, low, high, default in FX[effect.kind][1]:
            spin = decimal(low, high, controls.get(key, default), digits=3)
            spin.valueChanged.connect(lambda value, key=key: self._parameter(index, key, value))
            self.form.addRow(label, spin)

    def _enable(self, index, active):
        effect = self.effects[index]
        self.effects[index] = replace(effect, enabled=active)
        caption = Path(effect.path).stem if effect.kind == 'VST3' else FX[effect.kind][0]
        self.list.item(index).setText(caption + (' · 已旁通' if not active else ''))

    def _parameter(self, index, key, value):
        effect = self.effects[index]
        controls = dict(effect.controls)
        controls[key] = value
        self.effects[index] = replace(effect, controls=tuple(controls.items()))


class PianoRoll(QWidget):
    picked = Signal(int)

    def __init__(self, clip, beat, parent=None):
        super().__init__(parent)
        self.setAccessibleName('钢琴卷帘')
        self.setMinimumSize(820, 128 * 16 + 25)
        self.notes = list(clip.notes)
        self.clip = clip
        self.beat = beat
        self.grid = max(1, round(beat / 4))
        self.chosen = -1
        self.drag = None

    @property
    def scale(self):
        return (self.width() - 53) / self.clip.length

    def paintEvent(self, event):
        painter = QPainter(self)
        bounds = event.rect()
        painter.fillRect(bounds, QColor('#ffffff'))
        for row in range(max(0, (bounds.top() - 24) // 16), min(128, (bounds.bottom() - 24) // 16 + 1)):
            key = 127 - row
            y = 24 + row * 16
            black = key % 12 in (1, 3, 6, 8, 10)
            painter.fillRect(0, y, 49, 15, QColor('#23364b' if black else '#e8eff8'))
            painter.fillRect(49, y, self.width() - 49, 15, QColor('#edf3fb' if black else '#f9fbfe'))
            if key % 12 == 0:
                painter.setPen(QColor('#17283e'))
                painter.drawText(8, y + 13, f'C{key // 12 - 1}')
        painter.setPen(QColor('#d1ddef'))
        grid = self.grid * max(1, ceil(13 / (self.grid * self.scale)))
        for frame in range(0, self.clip.length, grid):
            x = 50 + round(frame * self.scale)
            painter.drawLine(x, 24, x, self.height())
        for index, note in enumerate(self.notes):
            start = max(self.clip.offset, note.start)
            end = min(self.clip.offset + self.clip.length, note.start + note.length)
            y = 24 + (127 - note.key) * 16
            if start < end and bounds.top() - 16 <= y <= bounds.bottom():
                x = 50 + (start - self.clip.offset) * self.scale
                painter.setPen(QColor('#194abc'))
                painter.setBrush(QColor('#2858da' if index == self.chosen else '#9dbaf3'))
                painter.drawRoundedRect(QRectF(x, y + 2, max(2, (end - start) * self.scale), 12), 3, 3)

    def _point(self, event):
        key = max(0, min(127, 127 - int(event.position().y() - 24) // 16))
        frame = self.clip.offset + max(0, (event.position().x() - 50) / self.scale)
        return key, frame

    def mousePressEvent(self, event):
        if event.position().x() < 50 or event.position().y() < 24:
            return
        key, frame = self._point(event)
        self.chosen = next((i for i, note in enumerate(self.notes)
                            if note.key == key and note.start <= frame < note.start + note.length), -1)
        if event.button() == Qt.MouseButton.RightButton:
            if self.chosen >= 0:
                self.notes.pop(self.chosen)
                self.chosen = -1
        elif event.button() == Qt.MouseButton.LeftButton:
            if self.chosen == -1:
                start = min(self.clip.offset + self.clip.length - 1, int(frame // self.grid) * self.grid)
                self.notes.append(Note(max(self.clip.offset, start), self.grid, key))
                self.chosen = len(self.notes) - 1
                self.drag = ('resize', frame, self.notes[self.chosen])
            else:
                note = self.notes[self.chosen]
                operation = 'resize' if (note.start + note.length - frame) * self.scale < 6 else 'move'
                self.drag = (operation, frame, note)
        self.picked.emit(self.chosen)
        self.update()

    def mouseMoveEvent(self, event):
        if self.drag is None or self.chosen < 0:
            return
        operation, origin, note = self.drag
        key, frame = self._point(event)
        distance = round((frame - origin) / self.grid) * self.grid
        limit = self.clip.offset + self.clip.length
        if operation == 'move':
            start = max(self.clip.offset, min(limit - 1, note.start + distance))
            updated = replace(note, key=key, start=start, length=min(note.length, limit - start))
        else:
            updated = replace(note, length=min(limit - note.start, max(1, note.length + distance)))
        self.notes[self.chosen] = updated
        self.update()

    def mouseReleaseEvent(self, _):
        self.drag = None


class PianoEditor(QDialog):
    def __init__(self, clip, project, parent):
        super().__init__(parent)
        self.setWindowTitle(f'钢琴卷帘 · {clip.name}')
        self.resize(925, 550)
        layout = QVBoxLayout(self)
        tools = QHBoxLayout()
        grid = QComboBox()
        for duration in (4, 8, 16, 32):
            grid.addItem(f'1/{duration}', max(1, round(project.beat * 4 / duration)))
        grid.setCurrentIndex(2)
        self.roll = PianoRoll(clip, project.beat)
        grid.currentIndexChanged.connect(lambda _: setattr(self.roll, 'grid', grid.currentData()))
        align = MotionButton('量化')
        align.clicked.connect(self._quantize)
        self.velocity = integer(1, 127, 90)
        self.velocity.setEnabled(False)
        self.roll.picked.connect(self._selected)
        self.velocity.valueChanged.connect(self._velocity)
        for widget in (status_label('网格'), grid, align, status_label('力度'), self.velocity):
            tools.addWidget(widget)
        tools.addStretch()
        layout.addLayout(tools)
        layout.addWidget(status_label('单击添加音符，拖动移动或调整长度，右键删除。'))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.roll)
        layout.addWidget(scroll)
        notes = clip.notes
        center = round(sum(note.key for note in notes) / len(notes)) if notes else 60
        scroll.verticalScrollBar().setValue((127 - center) * 16 - 150)
        buttons(self, layout)

    def _quantize(self):
        self.roll.notes = list(quantize(self.roll.notes, self.roll.grid))
        self.roll.update()

    def _selected(self, index):
        self.velocity.setEnabled(index >= 0)
        if index >= 0:
            self.velocity.blockSignals(True)
            self.velocity.setValue(self.roll.notes[index].velocity)
            self.velocity.blockSignals(False)

    def _velocity(self, velocity):
        index = self.roll.chosen
        if index >= 0:
            self.roll.notes[index] = replace(self.roll.notes[index], velocity=velocity)

    @property
    def notes(self):
        return tuple(sorted(self.roll.notes, key=lambda note: (note.start, note.key)))
