from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QUrl, Signal
from PySide6.QtGui import (QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
                           QRadialGradient)
from PySide6.QtWidgets import (QAbstractItemView, QDoubleSpinBox, QFrame, QHBoxLayout, QLabel, QListWidget, QSizePolicy, QSlider,
                               QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

from . import theme


def fmt_time(sec: float, frac: bool = True) -> str:
    sec = max(0.0, sec)
    m, s = divmod(sec, 60)
    h, m = divmod(int(m), 60)
    if h:
        return f"{h}:{m:02d}:{s:05.2f}" if frac else f"{h}:{m:02d}:{int(s):02d}"
    return f"{m:d}:{s:05.2f}" if frac else f"{m:d}:{int(s):02d}"


class Card(QFrame):
    def __init__(self, title: str, parent=None, right_widget: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 14)
        lay.setSpacing(8)
        head = QHBoxLayout()
        t = QLabel(title.upper())
        t.setObjectName("CardTitle")
        head.addWidget(t)
        head.addStretch(1)
        if right_widget:
            head.addWidget(right_widget)
        lay.addLayout(head)
        self.body = QVBoxLayout()
        self.body.setSpacing(6)
        lay.addLayout(self.body)


class SliderRow(QWidget):
    """Label + slider + number box. Emits changed(value) live and committed() when the user lets go."""
    changed = Signal(float)
    committed = Signal()

    def __init__(self, label: str, lo: float, hi: float, default: float = 0.0, step: float = 1.0,
                 decimals: int = 0, suffix: str = "", parent=None, tip: str = ""):
        super().__init__(parent)
        self.scale = 10 ** decimals
        self.default = default
        self._block = False
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.label = QLabel(label)
        self.label.setFixedWidth(92)
        self.label.setObjectName("Subtle")
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(int(round(lo * self.scale)), int(round(hi * self.scale)))
        self.slider.setSingleStep(max(1, int(round(step * self.scale))))
        self.slider.setPageStep(max(1, int(round(step * self.scale * 10))))
        self.spin = QDoubleSpinBox()
        self.spin.setRange(lo, hi)
        self.spin.setDecimals(decimals)
        self.spin.setSingleStep(step)
        self.spin.setSuffix(suffix)
        self.spin.setFixedWidth(78)
        self.spin.setAlignment(Qt.AlignRight)
        self.spin.setKeyboardTracking(False)
        lay.addWidget(self.label)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.spin)
        if tip:
            self.setToolTip(tip)
        self.slider.valueChanged.connect(self._from_slider)
        self.slider.sliderReleased.connect(self.committed)
        self.spin.valueChanged.connect(self._from_spin)
        self.set_value(default)
        self.label.mouseDoubleClickEvent = lambda e: self._reset()

    def _reset(self):
        self.set_value(self.default)
        self.changed.emit(self.default)
        self.committed.emit()

    def _from_slider(self, v):
        if self._block:
            return
        val = v / self.scale
        self._block = True
        self.spin.setValue(val)
        self._block = False
        self.changed.emit(val)
        if not self.slider.isSliderDown():
            self.committed.emit()

    def _from_spin(self, v):
        if self._block:
            return
        self._block = True
        self.slider.setValue(int(round(v * self.scale)))
        self._block = False
        self.changed.emit(v)
        self.committed.emit()

    def set_value(self, v: float):
        self._block = True
        self.slider.setValue(int(round(v * self.scale)))
        self.spin.setValue(v)
        self._block = False

    def value(self) -> float:
        return self.spin.value()


class RangeSlider(QWidget):
    """Two-handle slider for trimming. Values are frames."""
    rangeChanged = Signal(int, int)
    released = Signal()
    handleMoved = Signal(int)        # frame of the handle being dragged (for live preview)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(36)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._max = 100
        self._lo = 0
        self._hi = 100
        self._drag = None
        self._pos_marker = -1
        self.setMouseTracking(True)

    def set_range(self, maximum: int, lo: int, hi: int):
        self._max = max(1, maximum)
        self._lo = max(0, min(lo, self._max))
        self._hi = max(self._lo + 1, min(hi, self._max))
        self.update()

    def set_marker(self, frame: int):
        self._pos_marker = frame
        self.update()

    def values(self):
        return self._lo, self._hi

    def _x(self, v):
        m = 10
        return m + (self.width() - 2 * m) * v / self._max

    def _v(self, x):
        m = 10
        return int(round((x - m) / max(1, self.width() - 2 * m) * self._max))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cy = self.height() / 2
        m = 10
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#2a3145"))
        p.drawRoundedRect(QRectF(m, cy - 5, self.width() - 2 * m, 10), 5, 5)
        x1, x2 = self._x(self._lo), self._x(self._hi)
        g = QLinearGradient(x1, 0, x2, 0)
        g.setColorAt(0, QColor("#06b6d4"))
        g.setColorAt(1, QColor("#8b5cf6"))
        p.setBrush(g)
        p.drawRoundedRect(QRectF(x1, cy - 5, max(2, x2 - x1), 10), 5, 5)
        if 0 <= self._pos_marker <= self._max:
            xm = self._x(self._pos_marker)
            p.setPen(QPen(QColor("white"), 2))
            p.drawLine(QPointF(xm, cy - 11), QPointF(xm, cy + 11))
        for x in (x1, x2):
            p.setPen(QPen(QColor(theme.ACCENT), 2))
            p.setBrush(QColor("white"))
            p.drawRoundedRect(QRectF(x - 6, cy - 13, 12, 26), 4, 4)

    def mousePressEvent(self, e):
        x = e.position().x()
        d1, d2 = abs(x - self._x(self._lo)), abs(x - self._x(self._hi))
        self._drag = "lo" if d1 <= d2 else "hi"
        self.mouseMoveEvent(e)

    def mouseMoveEvent(self, e):
        if not self._drag:
            return
        v = max(0, min(self._max, self._v(e.position().x())))
        if self._drag == "lo":
            self._lo = min(v, self._hi - 1)
            self.handleMoved.emit(self._lo)
        else:
            self._hi = max(v, self._lo + 1)
            self.handleMoved.emit(self._hi - 1)
        self.update()
        self.rangeChanged.emit(self._lo, self._hi)

    def mouseReleaseEvent(self, e):
        if self._drag:
            self._drag = None
            self.released.emit()


class TimelineBar(QWidget):
    """Whole-project timeline: coloured clip blocks + playhead; click / drag to seek."""
    seek = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(54)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.blocks = []        # (start, length, name, color, selected)
        self.total = 0
        self.pos = 0
        self._dragging = False

    def set_data(self, blocks, total):
        self.blocks = blocks
        self.total = total
        self.update()

    def set_pos(self, f):
        self.pos = f
        self.update()

    def _x(self, f):
        return 4 + (self.width() - 8) * (f / max(1, self.total))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = self.height()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#10141d"))
        p.drawRoundedRect(QRectF(0, 8, self.width(), h - 16), 9, 9)
        if not self.total:
            p.setPen(QColor(theme.MUTED))
            p.drawText(self.rect(), Qt.AlignCenter, "Empty timeline")
            return
        f = QFont(self.font())
        f.setPointSizeF(8.5)
        f.setBold(True)
        p.setFont(f)
        for (st, ln, name, color, sel) in self.blocks:
            x1, x2 = self._x(st), self._x(st + ln)
            r = QRectF(x1 + 1, 12, max(3, x2 - x1 - 2), h - 24)
            c = QColor(color)
            c.setAlpha(230 if sel else 120)
            p.setPen(QPen(QColor("white"), 2) if sel else Qt.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(r, 6, 6)
            if r.width() > 30:
                p.setPen(QColor("#0b0d12"))
                p.drawText(r.adjusted(6, 0, -4, 0), Qt.AlignVCenter | Qt.AlignLeft,
                           p.fontMetrics().elidedText(name, Qt.ElideRight, int(r.width() - 10)))
        x = self._x(self.pos)
        p.setPen(QPen(QColor("white"), 2))
        p.drawLine(QPointF(x, 3), QPointF(x, h - 3))
        p.setBrush(QColor("white"))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(x, 5), 5, 5)

    def _emit(self, e):
        f = (e.position().x() - 4) / max(1, self.width() - 8) * self.total
        self.seek.emit(int(max(0, min(self.total - 1, f))))

    def mousePressEvent(self, e):
        self._dragging = True
        self._emit(e)

    def mouseMoveEvent(self, e):
        if self._dragging:
            self._emit(e)

    def mouseReleaseEvent(self, e):
        self._dragging = False


class PreviewView(QWidget):
    """Shows the rendered frame. Drag = move clip, wheel = zoom clip."""
    panBy = Signal(float, float)        # in percent of canvas
    zoomBy = Signal(float)
    dragFinished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.image: QImage | None = None
        self.round = True
        self.overlay_text = ""
        self.setMinimumSize(320, 320)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._last = None
        self.setCursor(Qt.OpenHandCursor)

    def set_image(self, img: QImage | None):
        self.image = img
        self.update()

    def _disc(self) -> QRectF:
        s = min(self.width(), self.height()) - 28
        return QRectF((self.width() - s) / 2, (self.height() - s) / 2, s, s)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        r = self._disc()
        # soft glow behind the fan
        glow = QRadialGradient(r.center(), r.width() * 0.62)
        glow.setColorAt(0.0, QColor(34, 211, 238, 28))
        glow.setColorAt(0.75, QColor(139, 92, 246, 14))
        glow.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(r.adjusted(-30, -30, 30, 30))
        path = QPainterPath()
        if self.round:
            path.addEllipse(r)
        else:
            path.addRoundedRect(r, 10, 10)
        p.setBrush(QColor("black"))
        p.drawPath(path)
        if self.image is not None:
            p.save()
            p.setClipPath(path)
            p.drawImage(r, self.image)
            p.restore()
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 30), 1.5))
        p.drawPath(path)
        if self.round:
            # fan hub
            c = r.center()
            p.setPen(QPen(QColor(255, 255, 255, 18), 1))
            p.drawEllipse(c, 6, 6)
        if self.overlay_text:
            p.setPen(QColor(theme.MUTED))
            p.drawText(r, Qt.AlignCenter | Qt.TextWordWrap, self.overlay_text)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._last = e.position()
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        if self._last is not None:
            d = e.position() - self._last
            self._last = e.position()
            s = self._disc().width()
            self.panBy.emit(d.x() / s * 100.0, d.y() / s * 100.0)

    def mouseReleaseEvent(self, e):
        if self._last is not None:
            self._last = None
            self.setCursor(Qt.OpenHandCursor)
            self.dragFinished.emit()

    def wheelEvent(self, e):
        steps = e.angleDelta().y() / 120.0
        self.zoomBy.emit(1.06 ** steps)


class PlaylistDelegate(QStyledItemDelegate):
    """Draws a playlist row: thumbnail, name, details, colour strip, progress."""

    def __init__(self, window):
        super().__init__(window)
        self.win = window

    def sizeHint(self, option, index):
        return QSize(260, 74)

    def paint(self, p: QPainter, option, index):
        info = index.data(Qt.UserRole + 1) or {}
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(option.rect).adjusted(4, 3, -4, -3)
        sel = bool(option.state & QStyle.State_Selected)
        hov = bool(option.state & QStyle.State_MouseOver)
        p.setPen(QPen(QColor(theme.ACCENT), 1.5) if sel else QPen(QColor(theme.BORDER), 1))
        p.setBrush(QColor("#1d2436" if sel else ("#191e2b" if hov else theme.PANEL2)))
        p.drawRoundedRect(r, 11, 11)
        # colour strip
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(info.get("color", theme.ACCENT)))
        p.drawRoundedRect(QRectF(r.left() + 6, r.top() + 10, 4, r.height() - 20), 2, 2)
        # thumbnail (round, like the fan)
        tr = QRectF(r.left() + 18, r.top() + 8, r.height() - 16, r.height() - 16)
        path = QPainterPath()
        path.addEllipse(tr)
        p.setBrush(QColor("black"))
        p.drawPath(path)
        thumb = info.get("thumb")
        if thumb is not None:
            p.save()
            p.setClipPath(path)
            tw, th = thumb.width(), thumb.height()
            s = max(tr.width() / tw, tr.height() / th)
            dr = QRectF(0, 0, tw * s, th * s)
            dr.moveCenter(tr.center())
            p.drawImage(dr, thumb)
            p.restore()
        p.setPen(QPen(QColor(255, 255, 255, 40), 1))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(tr)
        # index bubble
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 170))
        p.drawEllipse(QPointF(tr.right() - 4, tr.bottom() - 4), 9, 9)
        f = QFont(option.font)
        f.setPointSizeF(7.5)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor("white"))
        p.drawText(QRectF(tr.right() - 13, tr.bottom() - 13, 18, 18), Qt.AlignCenter, str(index.row() + 1))
        # text
        x = tr.right() + 12
        tw = r.right() - x - 10
        f = QFont(option.font)
        f.setPointSizeF(10)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(x, r.top() + 10, tw, 22), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(info.get("name", ""), Qt.ElideRight, int(tw)))
        f.setBold(False)
        f.setPointSizeF(8.5)
        p.setFont(f)
        err = info.get("error")
        if err:
            p.setPen(QColor(theme.DANGER))
            p.drawText(QRectF(x, r.top() + 34, tw, 30), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap,
                       p.fontMetrics().elidedText("Error: " + err, Qt.ElideRight, int(tw * 2)))
        elif info.get("loading"):
            p.setPen(QColor(theme.MUTED))
            p.drawText(QRectF(x, r.top() + 32, tw, 16), Qt.AlignLeft, f"Importing… {int(info.get('progress', 0) * 100)}%")
            br = QRectF(x, r.top() + 52, tw, 5)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#2a3145"))
            p.drawRoundedRect(br, 2.5, 2.5)
            p.setBrush(QColor(theme.ACCENT))
            p.drawRoundedRect(QRectF(br.left(), br.top(), br.width() * info.get("progress", 0), 5), 2.5, 2.5)
        else:
            p.setPen(QColor(theme.MUTED))
            p.drawText(QRectF(x, r.top() + 34, tw, 16), Qt.AlignLeft, info.get("detail", ""))
            tags = info.get("tags", "")
            if tags:
                p.setPen(QColor(theme.ACCENT2))
                p.drawText(QRectF(x, r.top() + 50, tw, 16), Qt.AlignLeft,
                           p.fontMetrics().elidedText(tags, Qt.ElideRight, int(tw)))
        p.restore()


def numpy_to_qimage(arr) -> QImage:
    import numpy as np
    arr = np.ascontiguousarray(arr)
    h, w = arr.shape[:2]
    img = QImage(arr.data, w, h, 3 * w, QImage.Format_RGB888)
    return img.copy()


def pil_to_qimage(im) -> QImage:
    import numpy as np
    return numpy_to_qimage(np.asarray(im.convert("RGB")))


class PlaylistList(QListWidget):
    """Playlist that reorders by drag AND accepts files dragged in from the SD panel / Explorer."""
    externalDrop = Signal(object, int)      # mime data, row to insert at

    def dragEnterEvent(self, e):
        if e.source() is not self and (e.mimeData().hasUrls() or e.mimeData().hasImage() or e.mimeData().hasText()):
            e.setDropAction(Qt.CopyAction)
            e.accept()
            return
        super().dragEnterEvent(e)

    def dragMoveEvent(self, e):
        if e.source() is not self:
            e.setDropAction(Qt.CopyAction)
            e.accept()
            return
        super().dragMoveEvent(e)

    def dropEvent(self, e):
        if e.source() is not self:
            idx = self.indexAt(e.position().toPoint())
            row = idx.row() if idx.isValid() else self.count()
            self.externalDrop.emit(e.mimeData(), row)
            e.setDropAction(Qt.CopyAction)
            e.accept()
            return
        super().dropEvent(e)


class CardList(QListWidget):
    """Files on the micro SD card; items can be dragged into the playlist."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragOnly)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)

    def mimeData(self, items):
        md = super().mimeData(items)            # keeps internal reordering working
        md.setUrls([QUrl.fromLocalFile(it.data(Qt.UserRole)) for it in items if it.data(Qt.UserRole)])
        return md

    def supportedDragActions(self):
        return Qt.CopyAction | Qt.MoveAction

    def dragEnterEvent(self, e):
        if e.source() is self:
            e.setDropAction(Qt.MoveAction)
            e.accept()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if e.source() is self:
            super().dragMoveEvent(e)
            e.setDropAction(Qt.MoveAction)
            e.accept()
        else:
            e.ignore()

    def dropEvent(self, e):
        if e.source() is self:
            e.setDropAction(Qt.MoveAction)
            super().dropEvent(e)
        else:
            e.ignore()


class CardDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(240, 46)

    def paint(self, p: QPainter, option, index):
        info = index.data(Qt.UserRole + 1) or {}
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(option.rect).adjusted(3, 2, -3, -2)
        sel = bool(option.state & QStyle.State_Selected)
        hov = bool(option.state & QStyle.State_MouseOver)
        p.setPen(QPen(QColor(theme.ACCENT), 1.2) if sel else Qt.NoPen)
        p.setBrush(QColor("#1d2436" if sel else ("#191e2b" if hov else "#141925")))
        p.drawRoundedRect(r, 9, 9)
        # little fan icon
        c = QPointF(r.left() + 20, r.center().y())
        ok = bool(info.get("device"))
        p.setPen(QPen(QColor(theme.ACCENT if ok else theme.MUTED), 2))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(c, 11, 11)
        p.setPen(QPen(QColor(theme.ACCENT2 if ok else theme.MUTED), 2))
        for dx, dy in ((0, -7), (6, 4), (-6, 4)):
            p.drawLine(c, QPointF(c.x() + dx, c.y() + dy))
        x = r.left() + 40
        tw = r.right() - x - 8
        f = QFont(option.font)
        f.setPointSizeF(9.5)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(x, r.top() + 4, tw, 20), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(info.get("name", ""), Qt.ElideMiddle, int(tw)))
        f.setBold(False)
        f.setPointSizeF(8)
        p.setFont(f)
        p.setPen(QColor(theme.MUTED if ok else theme.DANGER))
        p.drawText(QRectF(x, r.top() + 22, tw, 18), Qt.AlignLeft | Qt.AlignVCenter, info.get("detail", ""))
        p.restore()
