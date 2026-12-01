from __future__ import annotations

import os
import sqlite3
import subprocess
import time

from PySide6.QtCore import QObject, QStandardPaths, Qt, QThread, Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QProgressBar, QPushButton, QRadioButton, QTextBrowser, QVBoxLayout)

from .. import exporter
from .. import fanformat as ff
from ..project import Timeline
from . import theme
from .widgets import fmt_time


class _Worker(QObject):
    progress = Signal(int, int, str)
    finished = Signal(bool, str)

    def __init__(self, job):
        super().__init__()
        self.job = job
        self.cancel = False

    def run(self):
        try:
            msg = self.job(self)
            self.finished.emit(True, msg or "Done")
        except exporter.Cancelled:
            self.finished.emit(False, "Cancelled")
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            self.finished.emit(False, f"Error: {e}")


class ExportDialog(QDialog):
    """Export .bin (whole playlist or each clip) or .mp4."""

    def __init__(self, parent, timeline: Timeline, settings, project_name: str, kind: str = "bin",
                 last_dir: str = "", only_clip_index: int | None = None, sd_card=None):
        super().__init__(parent)
        self.tl = timeline
        self.settings = settings
        self.kind = kind
        self.only = only_clip_index
        self.dev = ff.DEVICE_BY_NAME.get(settings.device, ff.DEFAULT_DEVICE)
        desktop = QStandardPaths.writableLocation(QStandardPaths.DesktopLocation)
        self.out_dir = last_dir if last_dir and os.path.isdir(last_dir) else desktop
        self.pc_dir = self.out_dir
        self.sd_card = sd_card          # (Drive, folder) or None
        self.used_sd = False
        self.thread = None
        self.worker = None
        self.result_paths: list[str] = []
        self.setWindowTitle("Encode .bin" if kind == "bin" else "Export MP4 video")
        self.setMinimumWidth(580)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(12)
        title = QLabel("Export for " + self.dev.name if kind == "bin" else "Export MP4")
        title.setObjectName("Title")
        lay.addWidget(title)

        self.sd_cb = QCheckBox()
        if sd_card:
            drive, folder = sd_card
            self.sd_cb.setText(f"Write to SD card {drive.title()} ({drive.free / 1000000000.0:.1f} GB free)")
            self.sd_cb.setStyleSheet(f"font-weight: 600; color: {theme.ACCENT};")
            self.sd_cb.setChecked(True)
            self.sd_cb.toggled.connect(self._sd_toggled)
            lay.addWidget(self.sd_cb)

        row = QHBoxLayout()
        row.addWidget(QLabel("Folder"))
        self.dir_edit = QLineEdit(self.out_dir)
        row.addWidget(self.dir_edit, 1)
        self.browse_btn = QPushButton("Browse…")
        self.browse_btn.clicked.connect(self._browse)
        row.addWidget(self.browse_btn)
        lay.addLayout(row)
        if sd_card:
            self._sd_toggled(True)

        row = QHBoxLayout()
        row.addWidget(QLabel("Name  "))
        default_name = project_name or "playlist"
        if only_clip_index is not None:
            default_name = timeline.segments[only_clip_index].clip.name or default_name
        self.name_edit = QLineEdit(default_name)
        row.addWidget(self.name_edit, 1)
        self.ext_label = QLabel(".bin" if kind == "bin" else ".mp4")
        self.ext_label.setObjectName("Subtle")
        row.addWidget(self.ext_label)
        lay.addLayout(row)

        self.limit = QCheckBox("Limit filename to 10 bytes (5D Displayer behaviour)")
        self.limit.setChecked(True)
        self.fan_look = QCheckBox("Render LED simulation")
        self.mode_one = QRadioButton("Timeline → single .bin")
        self.mode_each = QRadioButton("One .bin per clip")
        self.mode_one.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.mode_one)
        grp.addButton(self.mode_each)
        if kind == "bin":
            lay.addWidget(self.limit)
            if only_clip_index is None and len(timeline.segments) > 1:
                lay.addWidget(self.mode_one)
                lay.addWidget(self.mode_each)
        else:
            self.fan_look.setChecked(True)
            lay.addWidget(self.fan_look)
        self.limit.toggled.connect(self._update_info)
        self.name_edit.textChanged.connect(self._update_info)
        self.mode_each.toggled.connect(self._update_info)

        self.info = QLabel()
        self.info.setObjectName("Badge")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)

        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        lay.addWidget(self.bar)
        self.status = QLabel("Ready")
        self.status.setObjectName("Subtle")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

        row = QHBoxLayout()
        self.open_btn = QPushButton("Show in folder")
        self.open_btn.setEnabled(False)
        self.open_btn.clicked.connect(self._open_folder)
        row.addWidget(self.open_btn)
        self.eject_btn = QPushButton("⏏  Eject card")
        self.eject_btn.setVisible(False)
        self.eject_btn.clicked.connect(self._eject)
        row.addWidget(self.eject_btn)
        row.addStretch(1)
        self.cancel_btn = QPushButton("Close")
        self.cancel_btn.clicked.connect(self._cancel_or_close)
        row.addWidget(self.cancel_btn)
        self.go_btn = QPushButton("Export")
        self.go_btn.setObjectName("Primary")
        self.go_btn.clicked.connect(self._start)
        row.addWidget(self.go_btn)
        lay.addLayout(row)
        self._update_info()

    def _frames(self):
        if self.only is not None:
            s = self.tl.segments[self.only]
            return s.length
        if self.kind == "bin" and exporter.is_single_still(self.tl):
            return 1
        return self.tl.total

    def _update_info(self):
        n = self._frames()
        if self.kind == "bin":
            nm = exporter.safe_name(self.name_edit.text(), self.limit.isChecked())
            if self.mode_each.isChecked() and self.only is None:
                cnt = len(self.tl.segments)
                txt = f"{cnt} files  ·  {fmt_time(n / ff.FPS)} total  ·  about {exporter.estimate_bytes(n, self.dev) / 1e6:.1f} MB"
            else:
                txt = (f"{nm}.bin  ·  {fmt_time(n / ff.FPS)}  ·  {n} frames  ·  "
                       f"about {exporter.estimate_bytes(n, self.dev) / 1e6:.1f} MB")
                if n == 1:
                    txt += "  ·  still (1 frame)"
        else:
            txt = f"{fmt_time(n / ff.FPS)}  ·  720×720  ·  20 fps"
        self.info.setText(txt)

    def _eject(self):
        if not self.sd_card:
            return
        drive = self.sd_card[0]
        if drive.label != "TEST CARD":
            from .. import sdcard
            sdcard.eject(drive.root)
        self.eject_btn.setEnabled(False)
        self.status.setText("Ejecting…")

    def _sd_toggled(self, on: bool):
        if on and self.sd_card:
            self.dir_edit.setText(self.sd_card[1])
        else:
            self.dir_edit.setText(self.pc_dir)
        self.dir_edit.setEnabled(not on)
        self.browse_btn.setEnabled(not on)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Export folder", self.dir_edit.text())
        if d:
            self.dir_edit.setText(d)
            self.pc_dir = d

    def _open_folder(self):
        if self.result_paths and os.path.exists(self.result_paths[0]):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(self.result_paths[0])])
        else:
            os.startfile(self.dir_edit.text())  # noqa: S606

    def _cancel_or_close(self):
        if self.worker and self.thread and self.thread.isRunning():
            self.worker.cancel = True
            self.status.setText("Cancelling…")
        else:
            self.accept()

    def closeEvent(self, e):
        if self.thread and self.thread.isRunning():
            self.worker.cancel = True
            self.thread.quit()
            self.thread.wait(3000)
        super().closeEvent(e)

    def _start(self):
        out = self.dir_edit.text().strip()
        to_sd = bool(self.sd_card and self.sd_cb.isChecked())
        if to_sd and not os.path.isdir(out):
            QMessageBox.warning(self, "Export", "SD card not found.")
            return
        os.makedirs(out, exist_ok=True)
        self.out_dir = out
        self.used_sd = to_sd
        limit = self.limit.isChecked()
        tl, settings = self.tl, self.settings
        kind = self.kind
        each = self.mode_each.isChecked() and self.only is None
        only = self.only
        name = self.name_edit.text()
        fan_look = self.fan_look.isChecked()
        self.result_paths = []
        # room on the card?
        if kind == "bin":
            import shutil as _sh
            need = exporter.estimate_bytes(self._frames(), self.dev)
            try:
                free = _sh.disk_usage(out).free
            except OSError:
                free = None
            if free is not None and need > free:
                QMessageBox.warning(self, "Export", f"Insufficient space: {need / 1000000.0:.0f} MB required, {free / 1000000.0:.0f} MB free.")
                return
            # card already numbered (01…, 02…)? give the new video the next number so it plays last
            if to_sd and not each:
                from .. import sdcard
                nn = sdcard.next_number(sdcard.list_card_files(self.sd_card[0].root))
                if nn and not name[:2].isdigit():
                    name = f"{nn:02d}{name}"
                    self.name_edit.setText(name)
            # replacing a video that's already there?
            if not each:
                target = os.path.join(out, exporter.safe_name(name, limit) + ".bin")
                if os.path.exists(target):
                    box = QMessageBox(QMessageBox.Question, "Export",
                                      f"{os.path.basename(target)} already exists"
                                      f"{' on the SD card' if to_sd else ''}.", parent=self)
                    keep = box.addButton("Keep both", QMessageBox.AcceptRole)
                    replace = box.addButton("Replace", QMessageBox.DestructiveRole)
                    box.addButton("Cancel", QMessageBox.RejectRole)
                    box.setDefaultButton(keep)
                    box.exec()
                    if box.clickedButton() is keep:
                        from .extras import unique_name
                        name = unique_name(name, {f.lower() for f in os.listdir(out)}, limit)
                        self.name_edit.setText(name)
                    elif box.clickedButton() is not replace:
                        return

        def unique(path):
            return path

        def job(w):
            t0 = time.time()

            def prog_factory(label, offset, total):
                def prog(i, n):
                    w.progress.emit(offset + i, total, label)
                return prog
            def stage(label, i, n):
                w.progress.emit(i, n, label)
            if kind == "mp4":
                path = os.path.join(out, exporter.safe_name(name, False) + ".mp4")
                exporter.write_mp4(tl, settings, path, fan_look, prog_factory("Rendering video", 0, tl.total),
                                   lambda: w.cancel, on_stage=stage)
                self.result_paths.append(path)
            elif each:
                total = tl.total
                for k, s in enumerate(tl.segments):
                    nm = exporter.safe_name(s.clip.name or f"clip{k + 1}", limit)
                    if limit:
                        nm = exporter.safe_name(f"{k + 1:02d}{nm}", True)
                    path = unique(os.path.join(out, nm + ".bin"))
                    seg_tl = _single_timeline(tl, k)
                    exporter.write_bin(seg_tl, settings, path, prog_factory(f"Clip {k + 1}/{len(tl.segments)}", s.start, total),
                                       lambda: w.cancel, on_stage=stage)
                    self.result_paths.append(path)
            elif only is not None:
                path = unique(os.path.join(out, exporter.safe_name(name, limit) + ".bin"))
                seg_tl = _single_timeline(tl, only)
                exporter.write_bin(seg_tl, settings, path, prog_factory("Encoding", 0, seg_tl.total), lambda: w.cancel,
                                   on_stage=stage)
                self.result_paths.append(path)
            else:
                path = unique(os.path.join(out, exporter.safe_name(name, limit) + ".bin"))
                exporter.write_bin(tl, settings, path, prog_factory("Encoding", 0, max(1, self._frames())),
                                   lambda: w.cancel, on_stage=stage)
                self.result_paths.append(path)
            size = sum(os.path.getsize(p) for p in self.result_paths)
            names = ", ".join(os.path.basename(p) for p in self.result_paths[:4])
            more = "…" if len(self.result_paths) > 4 else ""
            return f"Saved {names}{more}  ({size / 1e6:.1f} MB, {time.time() - t0:.0f}s)"

        self.worker = _Worker(job)
        self.thread = QThread(self)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self._on_progress)
        self.worker.finished.connect(self._on_done)
        self.worker.finished.connect(self.thread.quit)
        self.go_btn.setEnabled(False)
        self.cancel_btn.setText("Cancel")
        self.status.setText("Starting…")
        self.thread.start()

    def _on_progress(self, i, n, label):
        self.bar.setValue(int(1000 * i / max(1, n)))
        self.status.setText(f"{label}…  frame {i} / {n}")

    def _on_done(self, ok, msg):
        self.go_btn.setEnabled(True)
        self.cancel_btn.setText("Close")
        if ok:
            self.bar.setValue(1000)
            self.open_btn.setEnabled(True)
            if self.used_sd:
                msg += " → SD card"
                self.eject_btn.setVisible(True)
            self.status.setText("✔ " + msg)
            self.status.setStyleSheet(f"color: {theme.ACCENT};")
        else:
            self.status.setText(msg)
            self.status.setStyleSheet(f"color: {theme.DANGER};")


def _single_timeline(tl: Timeline, index: int) -> Timeline:
    """Timeline with only one clip (transitions from previous clip removed)."""
    import copy
    seg = tl.segments[index]
    c = copy.copy(seg.clip)
    c.transition = "cut"
    return Timeline([c], {c.source_path: seg.src} if seg.src else {})


def detect_5d_displayer_model() -> str | None:
    """Read 5D Displayer's own settings to see which fan model was last used on this PC."""
    for base in (r"C:\Program Files\5DDisplayer\5DDisplayer", r"C:\Program Files (x86)\5DDisplayer\5DDisplayer"):
        db = os.path.join(base, "cache", "appDB.db")
        if os.path.exists(db):
            try:
                con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                row = con.execute("SELECT value FROM preferences_table WHERE key='Device_Type'").fetchone()
                con.close()
                if row:
                    d = ff.DEVICE_BY_TYPE.get(int(row[0]))
                    return d.name if d else None
            except Exception:  # noqa: BLE001
                return None
    return None


class FanGuideDialog(QDialog):
    def __init__(self, parent, on_make_tests):
        super().__init__(parent)
        self.setWindowTitle("Device reference")
        self.setMinimumSize(640, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 20)
        t = QLabel("Device reference")
        t.setObjectName("Title")
        lay.addWidget(t)
        guess = detect_5d_displayer_model()
        rows = "".join(
            f"<tr><td><b>{d.name}</b></td><td align=center>{d.cols}</td><td align=center>{d.rows}</td>"
            f"<td align=center>{d.bits}-bit ({(2 ** d.bits) ** 3:,} colours)</td>"
            f"<td align=center>{'round' if d.rotate else '360° cylinder'}</td></tr>"
            for d in ff.DEVICES)
        guess_html = (f"<p style='color:{theme.ACCENT}'>5D Displayer config (appDB.db): last device = <b>{guess}</b></p>") if guess else ""
        html = f"""
        {guess_html}
        <table cellspacing=0 cellpadding=6 width=100% style='border-collapse:collapse'>
        <tr style='color:{theme.MUTED}'><td>Device</td><td align=center>LEDs / arm</td><td align=center>Spokes</td>
        <td align=center>Depth</td><td align=center>Geometry</td></tr>{rows}</table>
        <p style='color:{theme.MUTED}'>Frame = spokes × ⌈LEDs·3/8⌉ × bits bytes + 1600 B audio, 20 fps.
        Header byte 1 encodes the device type. A device mismatch produces a scrambled image.</p>
        <p style='color:{theme.MUTED}'>Test patterns: one 6 s .bin per device, labelled with its name.</p>
        """
        tb = QTextBrowser()
        tb.setHtml(html)
        lay.addWidget(tb, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        b = QPushButton("Write test patterns…")
        b.setObjectName("Primary")
        b.clicked.connect(lambda: on_make_tests(self))
        row.addWidget(b)
        c = QPushButton("Close")
        c.clicked.connect(self.accept)
        row.addWidget(c)
        lay.addLayout(row)


def make_test_files(parent, last_dir: str) -> str | None:
    d = QFileDialog.getExistingDirectory(parent, "Output directory", last_dir)
    if not d:
        return None
    for dev in ff.DEVICES:
        nm = dev.name.replace("F-", "")
        exporter.write_test_pattern(dev, os.path.join(d, nm + ".bin"))
    return d


class ShortcutsDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Keyboard shortcuts")
        self.setMinimumSize(460, 480)
        lay = QVBoxLayout(self)
        items = [
            ("Space", "Play / pause"), ("Ctrl+V", "Paste file / image / URL"), ("Ctrl+O", "Add media"),
            ("Ctrl+E", "Export .bin"), ("Ctrl+S", "Save project"), ("Ctrl+Z / Ctrl+Y", "Undo / redo"),
            ("Ctrl+D", "Duplicate clip"), ("Delete", "Remove clip"), ("Alt+↑ / Alt+↓", "Move clip up / down"),
            ("I / O", "Set in / out point"), (", / .", "Previous / next frame"),
            ("Home / End", "Jump to start / end"), ("Drag in preview", "Move the picture"),
            ("Mouse wheel in preview", "Zoom the picture"), ("Double-click a slider name", "Reset that slider"),
        ]
        html = "<table cellpadding=6 width=100%>" + "".join(
            f"<tr><td><b style='color:{theme.ACCENT}'>{k}</b></td><td>{v}</td></tr>" for k, v in items) + "</table>"
        tb = QTextBrowser()
        tb.setHtml(html)
        lay.addWidget(tb)
        c = QPushButton("Close")
        c.clicked.connect(self.accept)
        lay.addWidget(c, 0, Qt.AlignRight)
