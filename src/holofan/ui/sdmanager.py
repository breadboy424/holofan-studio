"""SD card manager: preview the fan videos on the card and manage them (play, rename, reorder, delete, copy)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time

import numpy as np
from PySide6.QtCore import QBuffer, QByteArray, QElapsedTimer, QIODevice, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QFileDialog, QFrame, QHBoxLayout, QInputDialog, QLabel,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox, QProgressBar, QPushButton, QSlider,
                               QStyle, QStyledItemDelegate, QVBoxLayout)

from .. import fanformat as ff
from .. import sdcard
from . import theme
from .widgets import PreviewView, fmt_time, numpy_to_qimage

THUMB = 84
PLAYER_PX = 460


class BinReader:
    """Random access to the frames of a fan .bin (opens the file per read, so the card is never kept locked)."""

    def __init__(self, path: str):
        self.path = path
        self.dev, self.hlen, self.n = ff.read_bin_info(path)

    def leds(self, k: int) -> np.ndarray:
        k = max(0, min(self.n - 1, k))
        with open(self.path, "rb") as f:
            f.seek(self.hlen + k * self.dev.frame_bytes)
            data = f.read(self.dev.video_bytes)
        return ff.bin_to_leds(data, self.dev)

    def image(self, k: int, size: int) -> np.ndarray:
        return ff.leds_to_sim(ff.INV_GAMMA_TAB[self.leds(k)], self.dev, size)

    def audio(self, start: int = 0) -> bytes:
        out = bytearray()
        fb, vb = self.dev.frame_bytes, self.dev.video_bytes
        with open(self.path, "rb") as f:
            for k in range(start, self.n):
                f.seek(self.hlen + k * fb + vb)
                out += f.read(ff.AUDIO_BYTES_PER_FRAME)
        return bytes(out)


class _ThumbSignals(QObject):
    thumb = Signal(str, QImage)


class CardFileDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(300, THUMB + 14)

    def paint(self, p: QPainter, option, index):
        info = index.data(Qt.UserRole + 1) or {}
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = option.rect.adjusted(4, 3, -4, -3)
        sel = bool(option.state & QStyle.State_Selected)
        hov = bool(option.state & QStyle.State_MouseOver)
        p.setPen(QPen(QColor(theme.ACCENT), 1.5) if sel else QPen(QColor(theme.BORDER), 1))
        p.setBrush(QColor("#1d2436" if sel else ("#191e2b" if hov else theme.PANEL2)))
        p.drawRoundedRect(r, 11, 11)
        # order number
        f = QFont(option.font)
        f.setBold(True)
        f.setPointSizeF(9)
        p.setFont(f)
        p.setPen(QColor(theme.MUTED))
        p.drawText(r.adjusted(10, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, f"{index.row() + 1:02d}")
        # round thumbnail
        tr = r.adjusted(38, 6, 0, -6)
        tr.setWidth(tr.height())
        path = QPainterPath()
        path.addEllipse(tr)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("black"))
        p.drawPath(path)
        th = info.get("thumb")
        if th is not None:
            p.save()
            p.setClipPath(path)
            p.drawImage(tr, th)
            p.restore()
        p.setPen(QPen(QColor(255, 255, 255, 40), 1))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(tr)
        x = tr.right() + 14
        tw = r.right() - x - 10
        f.setPointSizeF(10.5)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT))
        p.drawText(x, r.top() + 10, tw, 22, Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(info.get("name", ""), Qt.ElideMiddle, tw))
        f.setBold(False)
        f.setPointSizeF(8.8)
        p.setFont(f)
        ok = bool(info.get("device"))
        p.setPen(QColor(theme.MUTED if ok else theme.DANGER))
        p.drawText(x, r.top() + 34, tw, 18, Qt.AlignLeft | Qt.AlignVCenter, info.get("line1", ""))
        p.setPen(QColor(theme.MUTED))
        p.drawText(x, r.top() + 54, tw, 18, Qt.AlignLeft | Qt.AlignVCenter, info.get("line2", ""))
        p.restore()


class CardListWidget(QListWidget):
    filesDropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, e):
        if e.source() is not self and e.mimeData().hasUrls():
            e.setDropAction(Qt.CopyAction)
            e.accept()
            return
        super().dragEnterEvent(e)

    def dragMoveEvent(self, e):
        if e.source() is not self and e.mimeData().hasUrls():
            e.setDropAction(Qt.CopyAction)
            e.accept()
            return
        super().dragMoveEvent(e)

    def dropEvent(self, e):
        if e.source() is not self and e.mimeData().hasUrls():
            self.filesDropped.emit([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])
            e.accept()
            return
        super().dropEvent(e)


class SdManager(QDialog):
    """Non-modal window to preview and manage the videos on the fan's micro SD card."""

    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setWindowTitle("SD card — preview & manage")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        self.resize(1180, 760)
        self.drive = None
        self.files: list[sdcard.CardFile] = []
        self.thumbs: dict[tuple, QImage] = {}
        self.reader: BinReader | None = None
        self.frame = 0
        self.playing = False
        self.order_dirty = False
        self._sink = None
        self._buf = None
        self.tsig = _ThumbSignals()
        self.tsig.thumb.connect(self._on_thumb)
        self.clock = QElapsedTimer()
        self.play_start = 0
        self.timer = QTimer(self)
        self.timer.setInterval(15)
        self.timer.timeout.connect(self._tick)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)
        # ---- header
        h = QHBoxLayout()
        col = QVBoxLayout()
        self.title = QLabel("Micro SD card")
        self.title.setObjectName("Title")
        col.addWidget(self.title)
        self.space_label = QLabel()
        self.space_label.setObjectName("Subtle")
        col.addWidget(self.space_label)
        h.addLayout(col)
        h.addStretch(1)
        self.space_bar = QProgressBar()
        self.space_bar.setFixedWidth(220)
        self.space_bar.setTextVisible(False)
        h.addWidget(self.space_bar)
        b = QPushButton("⟳  Refresh")
        b.clicked.connect(self.reload)
        h.addWidget(b)
        self.eject_btn = QPushButton("⏏  Eject card")
        self.eject_btn.clicked.connect(self.eject)
        h.addWidget(self.eject_btn)
        lay.addLayout(h)

        body = QHBoxLayout()
        body.setSpacing(12)
        # ---- file list
        left = QFrame()
        left.setObjectName("Panel")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(12, 12, 12, 12)
        th = QHBoxLayout()
        t = QLabel("VIDEOS ON THE CARD")
        t.setObjectName("CardTitle")
        th.addWidget(t)
        self.count = QLabel()
        self.count.setObjectName("Badge")
        th.addWidget(self.count)
        th.addStretch(1)
        ll.addLayout(th)
        self.list = CardListWidget()
        self.list.setItemDelegate(CardFileDelegate(self))
        self.list.currentRowChanged.connect(self._select)
        self.list.model().rowsMoved.connect(self._moved)
        self.list.filesDropped.connect(self.copy_to_card)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.list.itemDoubleClicked.connect(lambda _: self.toggle_play())
        ll.addWidget(self.list, 1)
        self.order_bar = QFrame()
        self.order_bar.setObjectName("Card")
        ob = QHBoxLayout(self.order_bar)
        ob.setContentsMargins(10, 8, 10, 8)
        self.order_label = QLabel("Order modified.")
        self.order_label.setObjectName("Subtle")
        self.order_label.setWordWrap(True)
        ob.addWidget(self.order_label, 1)
        b = QPushButton("Undo")
        b.clicked.connect(self.reload)
        ob.addWidget(b)
        b = QPushButton("Save play order")
        b.setObjectName("Primary")
        b.setToolTip("Rename with NN prefixes and rewrite directory order")
        b.clicked.connect(self.save_order)
        ob.addWidget(b)
        self.order_bar.setVisible(False)
        ll.addWidget(self.order_bar)
        mv = QHBoxLayout()
        lab = QLabel("PLAY ORDER")
        lab.setObjectName("CardTitle")
        mv.addWidget(lab)
        mv.addStretch(1)
        for txt, tip, d in (("⤒", "Move to top", -999), ("▲", "Move up (Alt+Up)", -1),
                            ("▼", "Move down (Alt+Down)", 1), ("⤓", "Move to bottom", 999)):
            b = QPushButton(txt)
            b.setToolTip(tip)
            b.setFixedWidth(40)
            b.clicked.connect(lambda _=False, d=d: self.move_item(d))
            mv.addWidget(b)
        ll.addLayout(mv)
        from PySide6.QtGui import QShortcut, QKeySequence
        QShortcut(QKeySequence("Alt+Up"), self, lambda: self.move_item(-1))
        QShortcut(QKeySequence("Alt+Down"), self, lambda: self.move_item(1))
        tips = QLabel("Drag: reorder · Drop .bin: copy to card")
        tips.setObjectName("Subtle")
        tips.setWordWrap(True)
        ll.addWidget(tips)
        body.addWidget(left, 5)

        # ---- player
        right = QFrame()
        right.setObjectName("Panel")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(14, 12, 14, 14)
        rl.setSpacing(10)
        t = QLabel("PREVIEW")
        t.setObjectName("CardTitle")
        rl.addWidget(t)
        self.view = PreviewView()
        self.view.setCursor(Qt.ArrowCursor)
        rl.addWidget(self.view, 1)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.valueChanged.connect(self._slider_moved)
        rl.addWidget(self.slider)
        tr = QHBoxLayout()
        self.time = QLabel("0:00.00")
        self.time.setObjectName("Time")
        tr.addWidget(self.time)
        tr.addStretch(1)
        self.play_btn = QPushButton("▶")
        self.play_btn.setObjectName("PlayBtn")
        self.play_btn.clicked.connect(self.toggle_play)
        tr.addWidget(self.play_btn)
        tr.addStretch(1)
        self.sound_btn = QPushButton("🔊")
        self.sound_btn.setObjectName("Flat")
        self.sound_btn.setCheckable(True)
        self.sound_btn.setChecked(main.preview_audio)
        self.sound_btn.setToolTip("Audio track")
        tr.addWidget(self.sound_btn)
        self.total = QLabel("0:00.00")
        self.total.setObjectName("Time")
        tr.addWidget(self.total)
        rl.addLayout(tr)
        self.info = QLabel()
        self.info.setObjectName("Badge")
        self.info.setWordWrap(True)
        rl.addWidget(self.info)
        # actions
        g1 = QHBoxLayout()
        self.btn_edit = QPushButton("✎  Import to timeline")
        self.btn_edit.setToolTip("Import into timeline")
        self.btn_edit.clicked.connect(self.add_to_playlist)
        g1.addWidget(self.btn_edit)
        self.btn_rename = QPushButton("Rename")
        self.btn_rename.clicked.connect(self.rename)
        g1.addWidget(self.btn_rename)
        self.btn_copy = QPushButton("Copy to PC")
        self.btn_copy.clicked.connect(self.copy_to_pc)
        g1.addWidget(self.btn_copy)
        rl.addLayout(g1)
        g2 = QHBoxLayout()
        b = QPushButton("＋  Copy .bin to card")
        b.clicked.connect(self.pick_and_copy)
        g2.addWidget(b)
        g2.addStretch(1)
        self.btn_delete = QPushButton("🗑  Delete")
        self.btn_delete.setStyleSheet(f"color: {theme.DANGER};")
        self.btn_delete.clicked.connect(self.delete)
        g2.addWidget(self.btn_delete)
        rl.addLayout(g2)
        body.addWidget(right, 6)
        lay.addLayout(body, 1)
        self.reload()

    # ------------------------------------------------------------- loading
    def reload(self, select_path: str | None = None):
        keep = select_path or (self.files[self.list.currentRow()].path
                               if 0 <= self.list.currentRow() < len(self.files) else None)
        self.stop()
        self.drive = self.main.current_sd()
        self.order_dirty = False
        self.order_bar.setVisible(False)
        self.list.clear()
        if not self.drive:
            self.files = []
            self.title.setText("No SD card")
            self.space_label.setText("No removable drive.")
            self.space_bar.setValue(0)
            self.count.setText("0")
            self._select(-1)
            self.eject_btn.setEnabled(False)
            return
        d = self.drive
        try:
            du = shutil.disk_usage(d.root)
            d.free, d.total = du.free, du.total
        except OSError:
            pass
        self.eject_btn.setEnabled(True)
        self.title.setText(f"Micro SD card  {d.title()}")
        used = d.total - d.free
        self.space_label.setText(f"{used / 1e6:,.0f} MB used · {d.free / 1e9:.2f} GB free of {d.total / 1e9:.1f} GB")
        self.space_bar.setRange(0, 1000)
        self.space_bar.setValue(int(1000 * used / max(1, d.total)))
        self.files = sdcard.list_card_files(d.root)
        self.count.setText(str(len(self.files)))
        sel = 0
        for i, f in enumerate(self.files):
            it = QListWidgetItem()
            it.setData(Qt.UserRole, f.path)
            it.setData(Qt.UserRole + 1, self._info(f))
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled)
            self.list.addItem(it)
            if f.path == keep:
                sel = i
        if self.files:
            self.list.setCurrentRow(sel)
        else:
            self._select(-1)
        if any(f.device for f in self.files) and not sdcard.order_consistent(self.files):
            self.order_label.setText("Name order ≠ directory order. Save play order to normalise.")
            self.order_bar.setVisible(True)
        else:
            self.order_label.setText("Order modified.")
        todo = [f for f in self.files if f.device and self._tkey(f) not in self.thumbs]
        if todo:
            threading.Thread(target=self._make_thumbs, args=(todo,), daemon=True).start()

    @staticmethod
    def _tkey(f):
        return (f.path, f.size, f.mtime)

    def _info(self, f: sdcard.CardFile) -> dict:
        rel = os.path.relpath(f.path, self.drive.root) if self.drive else f.name
        date = time.strftime("%d %b %Y", time.localtime(f.mtime))
        if f.device:
            other = "  · other model!" if f.device != self.main.settings.device else ""
            line1 = f"{f.device} · {fmt_time(f.seconds)} · {f.frames} frames{other}"
        else:
            line1 = "Not a valid .bin"
        return {"name": rel, "device": f.device, "line1": line1, "line2": f"{f.size / 1e6:.1f} MB · {date}",
                "thumb": self.thumbs.get(self._tkey(f))}

    def _make_thumbs(self, todo):
        for f in todo:
            try:
                r = BinReader(f.path)
                img = r.image(min(r.n - 1, max(0, r.n // 3)), THUMB * 2)
                self.tsig.thumb.emit(f.path + "|" + str(f.size) + "|" + str(f.mtime), numpy_to_qimage(img))
            except Exception:  # noqa: BLE001
                continue

    def _on_thumb(self, key: str, img: QImage):
        path, size, mtime = key.rsplit("|", 2)
        self.thumbs[(path, int(size), float(mtime))] = img
        for i, f in enumerate(self.files):
            if f.path == path:
                it = self.list.item(i)
                if it:
                    it.setData(Qt.UserRole + 1, self._info(f))

    # ------------------------------------------------------------- player
    def _current(self) -> sdcard.CardFile | None:
        i = self.list.currentRow()
        if 0 <= i < len(self.files):
            path = self.list.item(i).data(Qt.UserRole)
            for f in self.files:
                if f.path == path:
                    return f
        return None

    def _select(self, _row):
        self.stop()
        f = self._current()
        has = f is not None
        for b in (self.btn_edit, self.btn_rename, self.btn_copy, self.btn_delete):
            b.setEnabled(has)
        self.reader = None
        if not f or not f.device:
            self.view.overlay_text = "Not a valid .bin" if f else "No selection"
            self.view.set_image(None)
            self.info.setText(f"{f.name} · {f.size / 1e6:.1f} MB" if f else "")
            self.slider.setRange(0, 0)
            self.total.setText("0:00.00")
            self.time.setText("0:00.00")
            return
        try:
            self.reader = BinReader(f.path)
        except Exception as e:  # noqa: BLE001
            self.view.overlay_text = f"Can't read this file: {e}"
            self.view.set_image(None)
            return
        self.view.overlay_text = ""
        self.view.round = self.reader.dev.rotate
        self.slider.blockSignals(True)
        self.slider.setRange(0, self.reader.n - 1)
        self.slider.setValue(0)
        self.slider.blockSignals(False)
        self.total.setText(fmt_time(self.reader.n / ff.FPS))
        date = time.strftime("%d %b %Y %H:%M", time.localtime(f.mtime))
        mismatch = (f"<br><span style='color:{theme.DANGER}'>Device {f.device} ≠ current {self.main.settings.device}</span>") if f.device != self.main.settings.device else ""
        self.info.setText(f"<b style='color:{theme.TEXT}'>{f.name}</b> · {f.device} · {fmt_time(f.seconds)} · "
                          f"{f.frames} frames · {f.size / 1e6:.1f} MB · {date}{mismatch}")
        self.frame = 0
        self._show()

    def _show(self):
        if not self.reader:
            return
        try:
            self.view.set_image(numpy_to_qimage(self.reader.image(self.frame, PLAYER_PX)))
        except OSError as e:
            self.stop()
            self.view.overlay_text = f"Card read error: {e}"
            self.view.set_image(None)
            return
        self.time.setText(fmt_time(self.frame / ff.FPS))
        self.slider.blockSignals(True)
        self.slider.setValue(self.frame)
        self.slider.blockSignals(False)

    def _slider_moved(self, v):
        self.frame = v
        if self.playing:
            self.play_start = v
            self.clock.restart()
            self._start_audio()
        self._show()

    def toggle_play(self):
        if not self.reader:
            return
        if self.playing:
            self.stop()
            return
        if self.frame >= self.reader.n - 1:
            self.frame = 0
        self.playing = True
        self.play_btn.setText("⏸")
        self.play_start = self.frame
        self.clock.start()
        self.timer.start()
        self._start_audio()

    def stop(self):
        self.playing = False
        self.timer.stop()
        self.play_btn.setText("▶")
        self._stop_audio()

    def _tick(self):
        f = self.play_start + int(self.clock.elapsed() * ff.FPS / 1000)
        if f >= self.reader.n:                       # loop like the fan does
            self.frame = 0
            self.play_start = 0
            self.clock.restart()
            self._start_audio()
        elif f == self.frame:
            return
        else:
            self.frame = f
        self._show()

    def _start_audio(self):
        self._stop_audio()
        if not self.sound_btn.isChecked() or not self.reader:
            return
        try:
            from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
            data = self.reader.audio(self.frame)
            arr = np.frombuffer(data, np.uint8)
            if len(arr) < 100 or not np.any(arr) or (arr.min() == arr.max()):
                return                                    # silent file
            fmt = QAudioFormat()
            fmt.setSampleRate(ff.AUDIO_RATE)
            fmt.setChannelCount(1)
            fmt.setSampleFormat(QAudioFormat.UInt8)
            dev = QMediaDevices.defaultAudioOutput()
            if dev.isNull():
                return
            self._bytes = QByteArray(data)
            self._buf = QBuffer()
            self._buf.setData(self._bytes)
            self._buf.open(QIODevice.ReadOnly)
            self._sink = QAudioSink(dev, fmt)
            self._sink.start(self._buf)
        except Exception:  # noqa: BLE001
            pass

    def _stop_audio(self):
        if self._sink is not None:
            self._sink.stop()
            self._sink = None
        if self._buf is not None:
            self._buf.close()
            self._buf = None

    # ------------------------------------------------------------- managing
    def _selected_paths(self):
        return [it.data(Qt.UserRole) for it in self.list.selectedItems()]

    def _changed(self, select=None):
        self.reload(select)
        self.main.refresh_sd(force=True, notify_manager=False)

    def _menu(self, pos):
        if self.list.indexAt(pos).row() < 0:
            return
        paths = self._selected_paths()
        m = QMenu(self)
        if len(paths) == 1:
            m.addAction("Play / pause", self.toggle_play)
            m.addAction("Rename…", self.rename)
        if len(paths) == 1:
            m.addAction("Move to top", lambda: self.move_item(-999))
            m.addAction("Move up", lambda: self.move_item(-1))
            m.addAction("Move down", lambda: self.move_item(1))
            m.addAction("Move to bottom", lambda: self.move_item(999))
            m.addSeparator()
        m.addAction("Import to timeline", self.add_to_playlist)
        m.addAction("Copy to PC…", self.copy_to_pc)
        if len(paths) == 1:
            m.addAction("Show in Explorer", lambda: subprocess.Popen(["explorer", "/select,", os.path.normpath(paths[0])]))
        m.addSeparator()
        m.addAction(f"Delete ({len(paths)})…", self.delete)
        m.exec(self.list.mapToGlobal(pos))

    def add_to_playlist(self):
        paths = self._selected_paths()
        if paths:
            self.main.add_paths(paths)
            self.main.raise_()
            self.main.msg(f"Imported {len(paths)} file(s)")

    def rename(self):
        f = self._current()
        if not f:
            return
        base = os.path.splitext(f.name)[0]
        txt, ok = QInputDialog.getText(self, "Rename", "New name (≤10 bytes recommended):",
                                       text=base)
        if not ok or not txt.strip() or txt.strip() == base:
            return
        new = os.path.join(os.path.dirname(f.path), re.sub(r'[<>:"/\\|?*]+', "_", txt.strip()) + ".bin")
        if os.path.exists(new):
            QMessageBox.warning(self, "Rename", "Name already exists.")
            return
        self.stop()
        self.reader = None
        try:
            os.rename(f.path, new)
        except OSError as e:
            QMessageBox.warning(self, "Rename", f"Couldn't rename:\n{e}")
            return
        self._changed(new)

    def delete(self):
        paths = self._selected_paths()
        if not paths:
            return
        names = "\n".join(os.path.basename(p) for p in paths[:15])
        more = f"\n…and {len(paths) - 15} more" if len(paths) > 15 else ""
        r = QMessageBox.warning(self, "Delete from SD card",
                                f"Permanently delete {len(paths)} file(s)?\n\n{names}{more}",
                                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if r != QMessageBox.Yes:
            return
        self.stop()
        self.reader = None
        errs = []
        for p in paths:
            try:
                os.remove(p)
            except OSError as e:
                errs.append(f"{os.path.basename(p)}: {e}")
        if errs:
            QMessageBox.warning(self, "Delete", "Delete failed:\n" + "\n".join(errs))
        self._changed()

    def copy_to_pc(self):
        paths = self._selected_paths()
        if not paths:
            return
        d = QFileDialog.getExistingDirectory(self, "Copy to…", self.main.qs.value("last_export_dir",
                                                                                os.path.expanduser("~")))
        if not d:
            return
        for p in paths:
            shutil.copy2(p, os.path.join(d, os.path.basename(p)))
        self.main.msg(f"Copied {len(paths)} file(s) to {d}")
        QMessageBox.information(self, "Copy to PC", f"Copied {len(paths)} file(s) to:\n{d}")

    def pick_and_copy(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Select .bin files",
                                                self.main.qs.value("last_export_dir", os.path.expanduser("~")),
                                                "Fan .bin (*.bin)")
        if paths:
            self.copy_to_card(paths)

    def copy_to_card(self, paths: list[str]):
        if not self.drive:
            return
        bins = [p for p in paths if p.lower().endswith(".bin") and os.path.isfile(p)]
        others = [p for p in paths if p not in bins]
        if others:
            QMessageBox.information(self, "Add to card",
                                    "Only .bin files can be copied to the card. Encode other media first.")
        if not bins:
            return
        dest_dir = sdcard.best_folder(self.drive.root, self.files)
        need = sum(os.path.getsize(p) for p in bins)
        if need > shutil.disk_usage(self.drive.root).free:
            QMessageBox.warning(self, "Add to card", "Insufficient space on card.")
            return
        warn = []
        for p in bins:
            try:
                dev, _, _ = ff.read_bin_info(p)
                if dev.name != self.main.settings.device:
                    warn.append(f"{os.path.basename(p)} is for {dev.name}")
            except Exception:  # noqa: BLE001
                warn.append(f"{os.path.basename(p)} is not a fan video")
        if warn and QMessageBox.question(self, "Add to card", "\n".join(warn) + "\n\nCopy anyway?") != QMessageBox.Yes:
            return
        last = None
        for p in bins:
            t = os.path.join(dest_dir, os.path.basename(p))
            if os.path.abspath(t) == os.path.abspath(p):
                continue
            if os.path.exists(t) and QMessageBox.question(self, "Add to card",
                                                          f"{os.path.basename(t)} is already on the card. Replace it?") != QMessageBox.Yes:
                continue
            shutil.copy2(p, t)
            last = t
        self._changed(last)

    def _moved(self, *args):
        self.order_dirty = True
        self.order_label.setText("Order modified.")
        self.order_bar.setVisible(True)
        self.list.viewport().update()

    def move_item(self, d: int):
        row = self.list.currentRow()
        if row < 0:
            return
        new = row + d if d in (-1, 1) else (0 if d < 0 else self.list.count() - 1)
        new = max(0, min(self.list.count() - 1, new))
        if new == row:
            return
        it = self.list.takeItem(row)
        self.list.insertItem(new, it)
        self.list.setCurrentRow(new)
        self._moved()

    def save_order(self):
        order = [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())]
        fan = [p for p in order if any(f.path == p and f.device for f in self.files)]
        cur = self._current()
        idx = fan.index(cur.path) if cur and cur.path in fan else None
        if self.main.save_card_order(fan, self):
            new_paths = [b for a, b in sdcard.plan_order(fan)]
            self.reload(new_paths[idx] if idx is not None else None)

    def eject(self):
        if not self.drive:
            return
        self.stop()
        self.reader = None
        if self.drive.label == "TEST CARD":
            self.main.msg("Test card can't be ejected")
            return
        sdcard.eject(self.drive.root)
        QTimer.singleShot(1500, lambda: (self.main.refresh_sd(force=True), self.reload()))
        QMessageBox.information(self, "Eject", "Ejecting…")

    def closeEvent(self, e):
        self.stop()
        super().closeEvent(e)
