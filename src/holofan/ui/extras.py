"""Effects library, Quick convert and Preferences windows."""
from __future__ import annotations

import os
import shutil
import threading
import time

import numpy as np
from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QProgressBar, QPushButton, QVBoxLayout)

from .. import effects, exporter, media, sdcard
from .. import fanformat as ff
from ..project import Timeline, canvas_size_for, fan_leds, hex_to_rgb
from . import theme
from .widgets import PreviewView, SliderRow, fmt_time, numpy_to_qimage


def _swatch_style(hexcol: str) -> str:
    return (f"QPushButton {{ background: {hexcol}; border: 2px solid {theme.BORDER}; border-radius: 9px;"
            f" min-width: 34px; max-width: 34px; min-height: 26px; }}")


# ===================================================================== effects library
class _GenSignals(QObject):
    done = Signal(str, str)        # path, error
    progress = Signal(int, int)


class EffectsDialog(QDialog):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setWindowTitle("Effects library")
        self.resize(980, 640)
        self.color = "#22d3ee"
        self.p = 0.0
        self.busy = False
        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(14)
        # left: list with thumbnails
        left = QVBoxLayout()
        t = QLabel("Effects library")
        t.setObjectName("Title")
        left.addWidget(t)
        sub = QLabel("Procedural animations, seamless loops.")
        sub.setObjectName("Subtle")
        sub.setWordWrap(True)
        left.addWidget(sub)
        self.list = QListWidget()
        self.list.setIconSize(QSize(64, 64))
        self.list.setSpacing(2)
        for name, (fn, needs_text, default_color, period) in effects.EFFECTS.items():
            img = effects.render(name, 0.25, 128, default_color, "Hi")
            pm = QPixmap.fromImage(numpy_to_qimage(np.asarray(img)))
            it = QListWidgetItem(QIcon(pm), "  " + name)
            it.setData(Qt.UserRole, name)
            it.setSizeHint(QSize(240, 72))
            self.list.addItem(it)
        self.list.currentRowChanged.connect(self._selected)
        left.addWidget(self.list, 1)
        lay.addLayout(left, 4)
        # right: live preview + options
        right = QFrame()
        right.setObjectName("Panel")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(14, 12, 14, 14)
        self.view = PreviewView()
        self.view.setCursor(Qt.ArrowCursor)
        rl.addWidget(self.view, 1)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        self.text = QLineEdit("HELLO")
        self.text.setPlaceholderText("Text (\\n = line break)")
        self.text.textChanged.connect(lambda: None)
        form.addRow("Text", self.text)
        crow = QHBoxLayout()
        self.swatch = QPushButton()
        self.swatch.clicked.connect(self._pick_color)
        crow.addWidget(self.swatch)
        self.rainbow = QCheckBox("Rainbow")
        crow.addWidget(self.rainbow)
        crow.addStretch(1)
        form.addRow("Colour", crow)
        self.seconds = QDoubleSpinBox()
        self.seconds.setRange(1, 120)
        self.seconds.setValue(8)
        self.seconds.setSuffix(" s")
        self.seconds.setDecimals(0)
        form.addRow("Length", self.seconds)
        rl.addLayout(form)
        self.fan_cb = QCheckBox("LED simulation")
        self.fan_cb.setChecked(True)
        rl.addWidget(self.fan_cb)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setVisible(False)
        rl.addWidget(self.bar)
        row = QHBoxLayout()
        row.addStretch(1)
        c = QPushButton("Close")
        c.clicked.connect(self.close)
        row.addWidget(c)
        self.add_btn = QPushButton("＋  Add to timeline")
        self.add_btn.setObjectName("Primary")
        self.add_btn.clicked.connect(self._add)
        row.addWidget(self.add_btn)
        rl.addLayout(row)
        lay.addWidget(right, 6)
        self.sig = _GenSignals()
        self.sig.done.connect(self._done)
        self.sig.progress.connect(lambda i, n: self.bar.setValue(int(100 * i / max(1, n))))
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self.list.setCurrentRow(0)

    def _name(self):
        it = self.list.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _rgb(self):
        return None if self.rainbow.isChecked() else hex_to_rgb(self.color)

    def _selected(self, _row):
        name = self._name()
        if not name:
            return
        _, needs_text, default_color, period = effects.EFFECTS[name]
        self.text.setEnabled(needs_text)
        if default_color is None:
            self.rainbow.setChecked(True)
        else:
            self.rainbow.setChecked(False)
            self.color = "#%02x%02x%02x" % default_color
        self.swatch.setStyleSheet(_swatch_style(self.color))
        self.p = 0.0

    def _pick_color(self):
        c = QColorDialog.getColor(QColor(self.color), self, "Effect colour")
        if c.isValid():
            self.color = c.name()
            self.rainbow.setChecked(False)
            self.swatch.setStyleSheet(_swatch_style(self.color))

    def _tick(self):
        name = self._name()
        if not name or not self.isVisible():
            return
        period = effects.EFFECTS[name][3]
        self.p = (self.p + 0.05 / period) % 1.0
        img = np.asarray(effects.render(name, self.p, 300, self._rgb(), self.text.text().replace("\\n", "\n")))
        if self.fan_cb.isChecked():
            dev = self.main.device()
            from PIL import Image
            cs = canvas_size_for(dev)
            canvas = np.asarray(Image.fromarray(img).resize((cs, cs)))
            img = ff.leds_to_sim(fan_leds(canvas, dev, self.main.settings), dev, 420)
        self.view.set_image(numpy_to_qimage(img))

    def _add(self):
        name = self._name()
        if not name or self.busy:
            return
        self.busy = True
        self.add_btn.setEnabled(False)
        self.bar.setVisible(True)
        self.bar.setValue(0)
        out = media.data_dir(os.path.join("media", "effects"))
        rgb, text, secs = self._rgb(), self.text.text().replace("\\n", "\n"), self.seconds.value()

        def work():
            try:
                path = effects.write_effect(name, out, secs, rgb, text,
                                            progress=lambda i, n: self.sig.progress.emit(i, n))
                self.sig.done.emit(path, "")
            except Exception as e:  # noqa: BLE001
                self.sig.done.emit("", str(e))
        threading.Thread(target=work, daemon=True).start()

    def _done(self, path, err):
        self.busy = False
        self.add_btn.setEnabled(True)
        self.bar.setVisible(False)
        if err:
            QMessageBox.warning(self, "Effects", f"Couldn't make the effect:\n{err}")
            return
        self.main.add_paths([path])
        self.main.msg(f"Added effect: {self._name()}")

    def closeEvent(self, e):
        self.timer.stop()
        super().closeEvent(e)

    def showEvent(self, e):
        self.timer.start()
        super().showEvent(e)


# ===================================================================== quick convert
class _QcSignals(QObject):
    row = Signal(int, str, str)       # row, status text, colour
    finished = Signal(str)


class QuickConvertDialog(QDialog):
    """Drop a bunch of GIFs / videos / pictures -> one .bin each, with the default look, in one click."""

    def __init__(self, main, paths=None):
        super().__init__(main)
        self.main = main
        self.setWindowTitle("Batch encode")
        self.resize(720, 560)
        self.setAcceptDrops(True)
        self.cancel = False
        self.running = False
        self.outputs: list[str] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        t = QLabel("Batch encode")
        t.setObjectName("Title")
        lay.addWidget(t)
        s = QLabel(f"Batch encode: one .bin per input ({main.settings.device}), default look applied.")
        s.setObjectName("Subtle")
        s.setWordWrap(True)
        lay.addWidget(s)
        self.list = QListWidget()
        lay.addWidget(self.list, 1)
        row = QHBoxLayout()
        b = QPushButton("＋  Add files…")
        b.clicked.connect(self._pick)
        row.addWidget(b)
        b = QPushButton("Remove")
        b.clicked.connect(lambda: [self.list.takeItem(self.list.row(i)) for i in self.list.selectedItems()])
        row.addWidget(b)
        b = QPushButton("Clear")
        b.clicked.connect(self.list.clear)
        row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.card = main.current_sd()
        self.sd_cb = QCheckBox()
        if self.card:
            self.sd_cb.setText(f"Write to SD card {self.card.title()}")
            self.sd_cb.setChecked(True)
            self.sd_cb.setStyleSheet(f"font-weight: 600; color: {theme.ACCENT};")
            lay.addWidget(self.sd_cb)
        frow = QHBoxLayout()
        frow.addWidget(QLabel("Folder"))
        from PySide6.QtCore import QStandardPaths
        self.dir = QLineEdit(main.qs.value("last_export_dir", "") or
                             QStandardPaths.writableLocation(QStandardPaths.DesktopLocation))
        frow.addWidget(self.dir, 1)
        self.browse = QPushButton("Browse…")
        self.browse.clicked.connect(lambda: self.dir.setText(QFileDialog.getExistingDirectory(self, "Folder",
                                                                                               self.dir.text()) or self.dir.text()))
        frow.addWidget(self.browse)
        self.folder_row = frow
        lay.addLayout(frow)
        self.sd_cb.toggled.connect(self._sd_toggled)
        self._sd_toggled(self.sd_cb.isChecked())
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        lay.addWidget(self.bar)
        self.status = QLabel("Ready")
        self.status.setObjectName("Subtle")
        lay.addWidget(self.status)
        brow = QHBoxLayout()
        self.eject_btn = QPushButton("⏏  Eject card")
        self.eject_btn.setVisible(False)
        self.eject_btn.clicked.connect(self._eject)
        brow.addWidget(self.eject_btn)
        brow.addStretch(1)
        self.close_btn = QPushButton("Close")
        self.close_btn.clicked.connect(self._close_or_cancel)
        brow.addWidget(self.close_btn)
        self.go = QPushButton("Encode all")
        self.go.setObjectName("Primary")
        self.go.clicked.connect(self._start)
        brow.addWidget(self.go)
        lay.addLayout(brow)
        self.sig = _QcSignals()
        self.sig.row.connect(self._row)
        self.sig.finished.connect(self._finished)
        for p in paths or []:
            self._add_path(p)

    def _sd_toggled(self, on):
        on = bool(on and self.card)
        self.dir.setEnabled(not on)
        self.browse.setEnabled(not on)

    def _add_path(self, p):
        if os.path.isdir(p):
            for f in sorted(os.listdir(p)):
                self._add_path(os.path.join(p, f))
            return
        k = media.kind_for_path(p)
        if k in ("image", "anim", "video") and os.path.isfile(p):
            it = QListWidgetItem(f"{os.path.basename(p)}")
            it.setData(Qt.UserRole, p)
            self.list.addItem(it)

    def _pick(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Files to convert",
                                                self.main.qs.value("last_media_dir", os.path.expanduser("~")),
                                                "GIFs, videos, pictures (*.gif *.webp *.mp4 *.mov *.avi *.mkv "
                                                "*.webm *.png *.jpg *.jpeg *.bmp);;All files (*)")
        for p in paths:
            self._add_path(p)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.isLocalFile():
                self._add_path(u.toLocalFile())

    def _row(self, i, text, color):
        it = self.list.item(i)
        if it:
            it.setText(text)
            it.setForeground(QColor(color))

    def _close_or_cancel(self):
        if self.running:
            self.cancel = True
            self.status.setText("Stopping after this file…")
        else:
            self.close()

    def _eject(self):
        if self.card and self.card.label != "TEST CARD":
            sdcard.eject(self.card.root)
            QTimer.singleShot(1500, lambda: self.main.refresh_sd(force=True))
            self.status.setText("Ejecting…")

    def _start(self):
        items = [(i, self.list.item(i).data(Qt.UserRole)) for i in range(self.list.count())]
        if not items:
            QMessageBox.information(self, "Batch encode", "No input files.")
            return
        to_sd = bool(self.card and self.sd_cb.isChecked())
        out = sdcard.best_folder(self.card.root, self.main.sd_files) if to_sd else self.dir.text().strip()
        try:
            os.makedirs(out, exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, "Batch encode", f"Can't use that folder:\n{e}")
            return
        if not to_sd:
            self.main.qs.setValue("last_export_dir", out)
        limit = self.main.pref_bool("pref_limit10", True)
        settings = self.main.settings
        main = self.main
        self.running, self.cancel = True, False
        self.go.setEnabled(False)
        self.close_btn.setText("Stop")
        self.outputs = []
        dev = main.device()

        # card already numbered (01…, 02…)? new videos continue the numbering so they play after the others
        nn = sdcard.next_number(sdcard.list_card_files(self.card.root)) if to_sd else None

        def work():
            nonlocal nn
            done = 0
            used = set(n.lower() for n in os.listdir(out))
            for k, (row, path) in enumerate(items):
                if self.cancel:
                    break
                base = os.path.basename(path)
                self.sig.row.emit(row, f"⏳  {base} — importing…", theme.ACCENT)
                try:
                    src = media.MediaSource(path, media.kind_for_path(path))
                    src.load()
                    if src.error:
                        raise RuntimeError(src.error)
                    clip = main.make_clip(path, src)
                    tl = Timeline([clip], {path: src})
                    stem = os.path.splitext(base)[0]
                    if nn:
                        stem = f"{min(nn, 99):02d}{stem}"
                        nn += 1
                    name = unique_name(stem, used, limit)
                    used.add(name.lower() + ".bin")
                    dest = os.path.join(out, name + ".bin")
                    need = exporter.estimate_bytes(tl.total, dev)
                    if shutil.disk_usage(out).free < need:
                        raise RuntimeError("not enough free space")
                    self.sig.row.emit(row, f"⏳  {base} — converting…", theme.ACCENT)
                    n = exporter.write_bin(tl, settings, dest, cancel=lambda: self.cancel,
                                           on_stage=lambda lab, i, t, r=row, b=base: self.sig.row.emit(
                                               r, f"⏳  {b} — {lab} {int(100 * i / max(1, t))}%", theme.ACCENT))
                    tags = []
                    if clip.bg_remove:
                        tags.append("background removed")
                    if clip.repeat > 1:
                        tags.append(f"looped ×{clip.repeat}")
                    extra = f"  ({', '.join(tags)})" if tags else ""
                    self.sig.row.emit(row, f"✔  {base}  →  {name}.bin · {fmt_time(n / ff.FPS)}{extra}",
                                      "#34d399")
                    self.outputs.append(dest)
                    done += 1
                except exporter.Cancelled:
                    self.sig.row.emit(row, f"■  {base} — stopped", theme.MUTED)
                    break
                except Exception as e:  # noqa: BLE001
                    self.sig.row.emit(row, f"✕  {base} — {e}", theme.DANGER)
            self.sig.finished.emit(f"Converted {done} of {len(items)} file(s)"
                                   + (" onto the SD card." if to_sd else f" into {out}"))
        self.bar.setRange(0, 0)
        threading.Thread(target=work, daemon=True).start()

    def _finished(self, msg):
        self.running = False
        self.go.setEnabled(True)
        self.close_btn.setText("Close")
        self.bar.setRange(0, 100)
        self.bar.setValue(100)
        self.status.setText(msg)
        to_sd = bool(self.card and self.sd_cb.isChecked())
        self.eject_btn.setVisible(to_sd and bool(self.outputs))
        self.main.refresh_sd(force=True)

    def closeEvent(self, e):
        if self.running:
            self.cancel = True
        super().closeEvent(e)


def unique_name(base: str, used: set, limit10: bool) -> str:
    """Short, file-system-safe name that isn't already used in the folder."""
    name = exporter.safe_name(base, limit10)
    if (name + ".bin").lower() not in used:
        return name
    for i in range(2, 1000):
        suffix = str(i)
        stem = name[: (10 - len(suffix)) if limit10 else len(name)]
        cand = f"{stem}{suffix}"
        if (cand + ".bin").lower() not in used:
            return cand
    return name + time.strftime("%H%M%S")


# ===================================================================== preferences
class PreferencesDialog(QDialog):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setWindowTitle("Preferences")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(10)
        t = QLabel("Preferences")
        t.setObjectName("Title")
        lay.addWidget(t)
        q = main
        self.auto_bg = QCheckBox("Auto-key solid backgrounds on import")
        self.auto_bg.setChecked(q.pref_bool("pref_auto_bg", True))
        lay.addWidget(self.auto_bg)
        self.limit = QCheckBox("Limit filenames to 10 bytes")
        self.limit.setChecked(q.pref_bool("pref_limit10", True))
        lay.addWidget(self.limit)
        self.autosave = QCheckBox("Autosave every 60 s")
        self.autosave.setChecked(q.pref_bool("pref_autosave", True))
        lay.addWidget(self.autosave)
        self.autoplay = QCheckBox("Autoplay preview on first import")
        self.autoplay.setChecked(q.pref_bool("pref_autoplay", False))
        lay.addWidget(self.autoplay)
        self.ask_model = QCheckBox("Detect device type from SD card contents")
        self.ask_model.setChecked(q.pref_bool("pref_card_model", True))
        lay.addWidget(self.ask_model)
        self.gif_min = SliderRow("GIF min. length", 0, 30, q.pref_float("pref_gif_min", 4.0), 0.5, 1, " s",
                                 tip="Minimum GIF duration via looping (0 = off)")
        lay.addWidget(self.gif_min)
        self.still = SliderRow("Still duration", 0.5, 60, q.pref_float("pref_still", 5.0), 0.5, 1, " s",
                               tip="Default duration for still images")
        lay.addWidget(self.still)
        row = QHBoxLayout()
        lab = QLabel("Default transition")
        lab.setObjectName("Subtle")
        row.addWidget(lab)
        self.trans = QComboBox()
        for txt, key in (("Cut", "cut"), ("Crossfade", "crossfade"), ("Dip to black", "black")):
            self.trans.addItem(txt, key)
        self.trans.setCurrentIndex(max(0, self.trans.findData(q.qs.value("pref_transition", "cut"))))
        row.addWidget(self.trans, 1)
        lay.addLayout(row)
        look = q.default_look()
        info = QLabel(("Default look: <b>custom</b>"
                       if look else "Default look: <b>none</b> (set via Edit → Use this clip's look for new clips)"))
        info.setObjectName("Subtle")
        info.setWordWrap(True)
        lay.addWidget(info)
        if look:
            b = QPushButton("Reset default look")
            b.clicked.connect(lambda: (q.qs.remove("default_look"), info.setText("Default look: <b>none</b>")))
            lay.addWidget(b, 0, Qt.AlignLeft)
        row = QHBoxLayout()
        row.addStretch(1)
        c = QPushButton("Cancel")
        c.clicked.connect(self.reject)
        row.addWidget(c)
        ok = QPushButton("Save")
        ok.setObjectName("Primary")
        ok.clicked.connect(self._save)
        row.addWidget(ok)
        lay.addLayout(row)

    def _save(self):
        q = self.main.qs
        for key, cb in (("pref_auto_bg", self.auto_bg), ("pref_limit10", self.limit),
                        ("pref_autosave", self.autosave), ("pref_autoplay", self.autoplay),
                        ("pref_card_model", self.ask_model)):
            q.setValue(key, "true" if cb.isChecked() else "false")
        q.setValue("pref_gif_min", self.gif_min.value())
        q.setValue("pref_still", self.still.value())
        q.setValue("pref_transition", self.trans.currentData())
        self.accept()
