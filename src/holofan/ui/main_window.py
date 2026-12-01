from __future__ import annotations

import copy
import html as htmlmod
import json
import math
import os
import re
import subprocess
import threading

import numpy as np
from PySide6.QtCore import (QBuffer, QByteArray, QElapsedTimer, QIODevice, QObject, QRunnable, QSettings, Qt,
                            QThreadPool, QTimer, Signal)
from PySide6.QtGui import QAction, QColor, QIcon, QImage, QKeySequence, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QColorDialog, QComboBox, QFileDialog,
                               QFrame,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidgetItem,
                               QMainWindow, QMenu, QMessageBox, QPushButton, QScrollArea,
                               QSplitter, QVBoxLayout, QWidget)

from .. import exporter
from .. import fanformat as ff
from .. import media
from .. import sdcard
from .. import smartcut
from ..project import LOOK_KEYS, Clip, ProjectSettings, Timeline, canvas_size_for, fan_leds
from . import theme
from .sdmanager import SdManager
from .extras import EffectsDialog, PreferencesDialog, QuickConvertDialog
from .dialogs import ExportDialog, FanGuideDialog, ShortcutsDialog, detect_5d_displayer_model, make_test_files
from .widgets import (Card, CardDelegate, CardList, PlaylistDelegate, PlaylistList, PreviewView, RangeSlider,
                      SliderRow, TimelineBar, fmt_time, numpy_to_qimage, pil_to_qimage)

APP_NAME = "HoloFan Studio"
PROJECT_FILTER = "HoloFan project (*.hfp)"
MEDIA_FILTER = ("Media (" + " ".join("*" + e for e in sorted(media.ALL_EXT)) + ");;"
                "GIFs (*.gif *.webp);;Videos (" + " ".join("*" + e for e in sorted(media.VIDEO_EXT)) + ");;"
                "Pictures (" + " ".join("*" + e for e in sorted(media.IMAGE_EXT)) + ");;Fan .bin (*.bin);;All files (*)")
PREVIEW_PX = 520
MIN_GIF_SECONDS = 4.0


class _Signals(QObject):
    mask_progress = Signal(str, str, int, int)
    mask_done = Signal(str, str)
    mask_error = Signal(str, str, str)
    progress = Signal(str)
    done = Signal(str)
    downloaded = Signal(list, str)


class _ImportTask(QRunnable):
    def __init__(self, src: media.MediaSource, sig: _Signals):
        super().__init__()
        self.src, self.sig = src, sig

    def run(self):
        self.src.load(lambda s: self.sig.progress.emit(s.path))
        self.sig.done.emit(self.src.path)


def app_icon() -> QIcon:
    pm = QPixmap(256, 256)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    from PySide6.QtGui import QConicalGradient, QPen
    g = QConicalGradient(128, 128, 0)
    for i, c in enumerate(["#22d3ee", "#8b5cf6", "#f472b6", "#fbbf24", "#34d399", "#22d3ee"]):
        g.setColorAt(i / 5, QColor(c))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#0d0f14"))
    p.drawEllipse(8, 8, 240, 240)
    p.setPen(QPen(g, 26))
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(34, 34, 188, 188)
    p.setPen(QPen(QColor("white"), 14, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(128, 128, 128, 62)
    p.drawLine(128, 128, 185, 160)
    p.drawLine(128, 128, 71, 160)
    p.setBrush(QColor("white"))
    p.setPen(Qt.NoPen)
    p.drawEllipse(114, 114, 28, 28)
    p.end()
    return QIcon(pm)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowIcon(app_icon())
        self.qs = QSettings(os.path.join(media.app_dir(), "settings.ini"), QSettings.IniFormat)
        self.clips: list[Clip] = []
        self.sources: dict[str, media.MediaSource] = {}
        self.settings = ProjectSettings()
        guess = detect_5d_displayer_model()
        self.settings.device = self.qs.value("device", guess or ff.DEFAULT_DEVICE.name)
        if self.settings.device not in ff.DEVICE_BY_NAME:
            self.settings.device = ff.DEFAULT_DEVICE.name
        self.settings.smooth = self.qs.value("smooth", "true") == "true"
        self.settings.gamma = self.qs.value("gamma", "true") == "true"
        self.project_path: str | None = None
        self.dirty = False
        self.tl = Timeline([], {})
        self.frame = 0
        self.playing = False
        self.fan_view = self.qs.value("fan_view", "true") == "true"
        self.undo_stack: list[str] = []
        self.redo_stack: list[str] = []
        self._loading_ui = False
        self._audio_cache = None
        self._audio_sink = None
        self._audio_buf = None
        self.preview_audio = self.qs.value("preview_audio", "true") == "true"
        self.pool = QThreadPool.globalInstance()
        self.pool.setMaxThreadCount(max(2, min(4, os.cpu_count() or 2)))
        self.sig = _Signals()
        self.sig.progress.connect(self._on_import_progress)
        self.sig.done.connect(self._on_import_done)
        self.sig.downloaded.connect(self._on_downloaded)
        self.sig.mask_progress.connect(self._on_mask_progress)
        self.sig.mask_done.connect(self._on_mask_done)
        self.sig.mask_error.connect(lambda p, m, e: self.msg(f"Smart cut-out failed: {e}", 12000))
        self.mask_worker = smartcut.MaskWorker(
            on_progress=lambda p, m, n, t: self.sig.mask_progress.emit(p, m, n, t),
            on_done=lambda p, m: self.sig.mask_done.emit(p, m),
            on_error=lambda p, m, e: self.sig.mask_error.emit(p, m, e))
        self.color_idx = 0
        self.clip_colors: dict[str, str] = {}

        self.play_timer = QTimer(self)
        self.play_timer.setInterval(15)
        self.play_timer.timeout.connect(self._tick)
        self.clock = QElapsedTimer()
        self.play_start_frame = 0
        self.render_timer = QTimer(self)
        self.render_timer.setSingleShot(True)
        self.render_timer.setInterval(0)
        self.render_timer.timeout.connect(self._render_now)
        self.rebuild_timer = QTimer(self)
        self.rebuild_timer.setSingleShot(True)
        self.rebuild_timer.setInterval(60)
        self.rebuild_timer.timeout.connect(self.rebuild)

        self._look_clipboard = None
        self._model_asked: set = set()
        self._build_ui()
        self._build_menu()
        self._build_shortcuts()
        self.setAcceptDrops(True)
        self.resize(1480, 900)
        self._restore_layout()
        self._push_undo(initial=True)
        self.rebuild()
        self._update_title()
        self.autosave_timer = QTimer(self)
        self.autosave_timer.setInterval(60000)
        self.autosave_timer.timeout.connect(self._autosave)
        self.autosave_timer.start()
        QTimer.singleShot(600, self._offer_recovery)

    # ================================================================ UI
    def _build_ui(self):
        # ---- status bar (created first: other widgets update it)
        sb = self.statusBar()
        self.sb_len = QLabel()
        self.sb_size = QLabel()
        self.sb_dev = QLabel()
        self.sb_msg = QLabel()
        sb.addWidget(self.sb_msg, 1)
        sb.addPermanentWidget(self.sb_len)
        sb.addPermanentWidget(self.sb_size)
        sb.addPermanentWidget(self.sb_dev)

        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- top bar
        top = QFrame()
        top.setObjectName("TopBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(18, 10, 18, 10)
        tl.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(36, 36))
        tl.addWidget(logo)
        tcol = QVBoxLayout()
        tcol.setSpacing(0)
        t = QLabel(APP_NAME)
        t.setObjectName("Title")
        st = QLabel("5D Displayer-compatible .bin editor")
        st.setObjectName("Subtle")
        tcol.addWidget(t)
        tcol.addWidget(st)
        tl.addLayout(tcol)
        tl.addSpacing(20)
        b = QPushButton("＋  Add media")
        b.setToolTip("Import media (Ctrl+O)")
        b.clicked.connect(self.add_media_dialog)
        tl.addWidget(b)
        b = QPushButton("⎘  Paste")
        b.setToolTip("Paste file, image or URL (Ctrl+V)")
        b.clicked.connect(self.paste)
        tl.addWidget(b)
        b = QPushButton("✦  Effects")
        b.setToolTip("Procedural animation library (Ctrl+L)")
        b.clicked.connect(self.open_effects)
        tl.addWidget(b)
        b = QPushButton("⚡  Batch")
        b.setToolTip("Batch encode to .bin (Ctrl+Shift+Q)")
        b.clicked.connect(lambda: self.quick_convert())
        tl.addWidget(b)
        b = QPushButton("Open .bin")
        b.setToolTip("Import existing .bin")
        b.clicked.connect(self.open_bin)
        tl.addWidget(b)
        tl.addStretch(1)
        lab = QLabel("Fan")
        lab.setObjectName("Subtle")
        tl.addWidget(lab)
        self.device_combo = QComboBox()
        for d in ff.DEVICES:
            self.device_combo.addItem(f"{d.name}   ·  {d.cols} LEDs", d.name)
        self.device_combo.setCurrentIndex(self.device_combo.findData(self.settings.device))
        self.device_combo.currentIndexChanged.connect(self._device_changed)
        self.device_combo.setMinimumWidth(190)
        tl.addWidget(self.device_combo)
        b = QPushButton("?")
        b.setToolTip("Device reference")
        b.setFixedWidth(36)
        b.clicked.connect(self.show_fan_guide)
        tl.addWidget(b)
        tl.addSpacing(8)
        b = QPushButton("MP4")
        b.setToolTip("Encode .mp4 (Ctrl+Shift+E)")
        b.clicked.connect(lambda: self.export("mp4"))
        tl.addWidget(b)
        self.export_btn = QPushButton("⬇  Export .bin")
        self.export_btn.setObjectName("Primary")
        self.export_btn.setToolTip("Encode .bin (Ctrl+E)")
        self.export_btn.clicked.connect(lambda: self.export("bin"))
        tl.addWidget(self.export_btn)
        outer.addWidget(top)

        split = QSplitter(Qt.Horizontal)
        self.main_split = split
        split.setHandleWidth(10)
        split.setChildrenCollapsible(False)
        body = QWidget()
        bl = QHBoxLayout(body)
        bl.setContentsMargins(12, 12, 12, 12)
        bl.addWidget(split)
        outer.addWidget(body, 1)

        # ---- playlist panel
        left = QFrame()
        left.setObjectName("Panel")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(12, 12, 12, 12)
        ll.setSpacing(8)
        h = QHBoxLayout()
        lt = QLabel("PLAYLIST")
        lt.setObjectName("CardTitle")
        h.addWidget(lt)
        self.count_label = QLabel("")
        self.count_label.setObjectName("Badge")
        h.addWidget(self.count_label)
        h.addStretch(1)
        for txt, tip, fn in (("↑", "Move up (Alt+Up)", lambda: self.move_clip(-1)),
                             ("↓", "Move down (Alt+Down)", lambda: self.move_clip(1)),
                             ("⧉", "Duplicate (Ctrl+D)", self.duplicate_clip),
                             ("✕", "Remove (Delete)", self.delete_clip)):
            bb = QPushButton(txt)
            bb.setObjectName("Flat")
            bb.setToolTip(tip)
            bb.clicked.connect(fn)
            h.addWidget(bb)
        ll.addLayout(h)
        self.list = PlaylistList()
        self.list.externalDrop.connect(self._external_drop)
        self.list.setItemDelegate(PlaylistDelegate(self))
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.list.setDefaultDropAction(Qt.MoveAction)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setMouseTracking(True)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.model().rowsMoved.connect(self._rows_moved)
        self.list.currentRowChanged.connect(self._selection_changed)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._list_menu)
        self.list.itemDoubleClicked.connect(lambda it: self.rename_clip())
        ll.addWidget(self.list, 1)
        self.empty_hint = QLabel("Drop media or Ctrl+V")
        self.empty_hint.setAlignment(Qt.AlignCenter)
        self.empty_hint.setObjectName("Subtle")
        ll.addWidget(self.empty_hint)
        left.setMinimumWidth(270)
        lsplit = QSplitter(Qt.Vertical)
        self.left_split = lsplit
        lsplit.setHandleWidth(10)
        lsplit.setChildrenCollapsible(False)
        lsplit.addWidget(left)
        lsplit.addWidget(self._build_sd_panel())
        lsplit.setSizes([560, 260])
        split.addWidget(lsplit)

        # ---- preview panel
        mid = QFrame()
        mid.setObjectName("Panel")
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(14, 12, 14, 14)
        ml.setSpacing(10)
        h = QHBoxLayout()
        pt = QLabel("PREVIEW")
        pt.setObjectName("CardTitle")
        h.addWidget(pt)
        h.addStretch(1)
        self.fan_btn = QPushButton("LED sim")
        self.fan_btn.setObjectName("SegL")
        self.fan_btn.setCheckable(True)
        self.fan_btn.setToolTip("Simulated LED output (polar resample)")
        self.canvas_btn = QPushButton("Canvas")
        self.canvas_btn.setObjectName("SegR")
        self.canvas_btn.setCheckable(True)
        self.fan_btn.setChecked(self.fan_view)
        self.canvas_btn.setChecked(not self.fan_view)
        self.fan_btn.clicked.connect(lambda: self._set_view(True))
        self.canvas_btn.clicked.connect(lambda: self._set_view(False))
        seg = QHBoxLayout()
        seg.setSpacing(0)
        seg.addWidget(self.fan_btn)
        seg.addWidget(self.canvas_btn)
        h.addLayout(seg)
        ml.addLayout(h)
        self.preview = PreviewView()
        self.preview.panBy.connect(self._pan_by)
        self.preview.zoomBy.connect(self._zoom_by)
        self.preview.dragFinished.connect(self.commit)
        ml.addWidget(self.preview, 1)
        self.timebar = TimelineBar()
        self.timebar.seek.connect(self.seek)
        ml.addWidget(self.timebar)
        tr = QHBoxLayout()
        self.time_label = QLabel("0:00.00")
        self.time_label.setObjectName("Time")
        tr.addWidget(self.time_label)
        tr.addStretch(1)
        for txt, tip, fn in (("⏮", "Previous clip", self.prev_clip), ("‹", "Previous frame (,)", lambda: self.step(-1))):
            bb = QPushButton(txt)
            bb.setObjectName("Round")
            bb.setToolTip(tip)
            bb.clicked.connect(fn)
            tr.addWidget(bb)
        self.play_btn = QPushButton("▶")
        self.play_btn.setObjectName("PlayBtn")
        self.play_btn.setToolTip("Play / pause (Space)")
        self.play_btn.clicked.connect(self.toggle_play)
        tr.addWidget(self.play_btn)
        for txt, tip, fn in (("›", "Next frame (.)", lambda: self.step(1)), ("⏭", "Next clip", self.next_clip)):
            bb = QPushButton(txt)
            bb.setObjectName("Round")
            bb.setToolTip(tip)
            bb.clicked.connect(fn)
            tr.addWidget(bb)
        tr.addStretch(1)
        self.loop_btn = QPushButton("⟲ Loop")
        self.loop_btn.setCheckable(True)
        self.loop_btn.setChecked(True)
        self.loop_btn.setObjectName("Flat")
        tr.addWidget(self.loop_btn)
        self.sound_btn = QPushButton("🔊")
        self.sound_btn.setCheckable(True)
        self.sound_btn.setChecked(self.preview_audio)
        self.sound_btn.setObjectName("Flat")
        self.sound_btn.setToolTip("Play sound in the preview")
        self.sound_btn.toggled.connect(self._toggle_preview_audio)
        tr.addWidget(self.sound_btn)
        self.total_label = QLabel("0:00.00")
        self.total_label.setObjectName("Time")
        tr.addWidget(self.total_label)
        ml.addLayout(tr)
        mid.setMinimumWidth(460)
        split.addWidget(mid)

        # ---- inspector
        right = QFrame()
        right.setObjectName("Panel")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(4, 4, 4, 4)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        rl.addWidget(scroll)
        insp = QWidget()
        self.insp_layout = QVBoxLayout(insp)
        self.insp_layout.setContentsMargins(8, 8, 8, 8)
        self.insp_layout.setSpacing(10)
        scroll.setWidget(insp)
        self._build_inspector()
        right.setMinimumWidth(390)
        split.addWidget(right)
        split.setSizes([300, 700, 420])
        split.setStretchFactor(1, 1)
        self._update_dev_info()

    def _build_inspector(self):
        L = self.insp_layout
        self.w = {}

        # -- fan settings
        fan = Card("Output")
        self.dev_info = QLabel()
        self.dev_info.setObjectName("Subtle")
        self.dev_info.setWordWrap(True)
        fan.body.addWidget(self.dev_info)
        row = QHBoxLayout()
        self.smooth_cb = QCheckBox("Supersample")
        self.smooth_cb.setToolTip("4× supersampled polar sampling. Off = nearest-pixel (5D Displayer).")
        self.smooth_cb.setChecked(self.settings.smooth)
        self.smooth_cb.toggled.connect(self._fan_setting_changed)
        self.gamma_cb = QCheckBox("LED gamma")
        self.gamma_cb.setToolTip("Apply 5D Displayer gamma LUT")
        self.gamma_cb.setChecked(self.settings.gamma)
        self.gamma_cb.toggled.connect(self._fan_setting_changed)
        row.addWidget(self.smooth_cb)
        row.addWidget(self.gamma_cb)
        row.addStretch(1)
        fan.body.addLayout(row)
        self.master = SliderRow("Gain", 20, 200, 100, 1, 0, "%",
                                tip="Global output gain")
        self.master.changed.connect(self._fan_setting_changed)
        self.master.committed.connect(self.commit)
        fan.body.addWidget(self.master)
        L.addWidget(fan)

        self.clip_cards = []
        # -- clip
        c = Card("Clip")
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Clip name")
        self.name_edit.editingFinished.connect(self._name_edited)
        c.body.addWidget(self.name_edit)
        self.clip_info = QLabel()
        self.clip_info.setObjectName("Subtle")
        self.clip_info.setWordWrap(True)
        c.body.addWidget(self.clip_info)
        row = QHBoxLayout()
        b = QPushButton("Apply look to all")
        b.setToolTip("Copy colour + framing to all clips")
        b.clicked.connect(self.apply_look_to_all)
        row.addWidget(b)
        b = QPushButton("Encode clip")
        b.clicked.connect(lambda: self.export("bin", only_selected=True))
        row.addWidget(b)
        c.body.addLayout(row)
        L.addWidget(c)
        self.clip_cards.append(c)

        # -- trim & timing
        c = Card("Trim & timing")
        self.range = RangeSlider()
        self.range.rangeChanged.connect(self._range_changed)
        self.range.handleMoved.connect(self._range_handle_moved)
        self.range.released.connect(self.commit)
        c.body.addWidget(self.range)
        row = QHBoxLayout()
        from PySide6.QtWidgets import QDoubleSpinBox
        self.in_spin = QDoubleSpinBox()
        self.out_spin = QDoubleSpinBox()
        for sp, lab in ((self.in_spin, "Start"), (self.out_spin, "End")):
            sp.setDecimals(2)
            sp.setSuffix(" s")
            sp.setSingleStep(0.05)
            sp.setKeyboardTracking(False)
            l2 = QLabel(lab)
            l2.setObjectName("Subtle")
            row.addWidget(l2)
            row.addWidget(sp, 1)
        self.in_spin.valueChanged.connect(self._trim_spin_changed)
        self.out_spin.valueChanged.connect(self._trim_spin_changed)
        c.body.addLayout(row)
        row = QHBoxLayout()
        b = QPushButton("In = playhead  [I]")
        b.clicked.connect(self.set_in_here)
        row.addWidget(b)
        b = QPushButton("Out = playhead  [O]")
        b.clicked.connect(self.set_out_here)
        row.addWidget(b)
        c.body.addLayout(row)
        self.trim_widgets = [self.range, self.in_spin, self.out_spin]
        self.w["still_duration"] = SliderRow("Duration", 0.5, 120, 5, 0.5, 1, " s", tip="Still duration")
        c.body.addWidget(self.w["still_duration"])
        self.w["speed"] = SliderRow("Speed", 0.1, 8, 1, 0.05, 2, "×")
        c.body.addWidget(self.w["speed"])
        self.w["repeat"] = SliderRow("Repeat", 1, 100, 1, 1, 0, "×", tip="Loop count")
        c.body.addWidget(self.w["repeat"])
        row = QHBoxLayout()
        self.w["reverse"] = QCheckBox("Reverse")
        self.w["boomerang"] = QCheckBox("Boomerang")
        self.w["boomerang"].setToolTip("Ping-pong")
        row.addWidget(self.w["reverse"])
        row.addWidget(self.w["boomerang"])
        row.addStretch(1)
        c.body.addLayout(row)
        self.len_label = QLabel()
        self.len_label.setObjectName("Badge")
        c.body.addWidget(self.len_label)
        L.addWidget(c)
        self.clip_cards.append(c)

        # -- colour
        reset_col = QPushButton("Reset")
        reset_col.setObjectName("Flat")
        reset_col.clicked.connect(lambda: self._reset_fields(["brightness", "contrast", "saturation", "hue",
                                                              "black_cutoff", "keep_black", "bg_remove", "bg_tol",
                                                              "smart_cut", "smart_edge"]))
        c = Card("Color", right_widget=reset_col)
        self.w["brightness"] = SliderRow("Brightness", -100, 100, 0)
        self.w["contrast"] = SliderRow("Contrast", -100, 100, 0)
        self.w["saturation"] = SliderRow("Saturation", -100, 100, 0)
        self.w["hue"] = SliderRow("Hue", -180, 180, 0, 1, 0, "°")
        self.w["black_cutoff"] = SliderRow("Black cutoff", 0, 100, 0,
                                           tip="Threshold on max channel; below → 0, remainder rescaled")
        for k in ("brightness", "contrast", "saturation", "hue", "black_cutoff"):
            c.body.addWidget(self.w[k])
        self.w["keep_black"] = QCheckBox("Preserve black")
        self.w["keep_black"].setToolTip("Force source pixels with max channel < 10 to 0 after grading")
        c.body.addWidget(self.w["keep_black"])
        row = QHBoxLayout()
        self.w["bg_remove"] = QCheckBox("Chroma key")
        self.w["bg_remove"].setToolTip("Chroma key one colour to black")
        row.addWidget(self.w["bg_remove"])
        self.bg_swatch = QPushButton()
        self.bg_swatch.setToolTip("Key colour")
        self.bg_swatch.clicked.connect(self._pick_bg_color)
        row.addWidget(self.bg_swatch)
        b = QPushButton("Detect")
        b.setToolTip("Estimate key colour from frame borders")
        b.clicked.connect(self._detect_bg)
        row.addWidget(b)
        row.addStretch(1)
        c.body.addLayout(row)
        self.w["bg_tol"] = SliderRow("Strength", 1, 100, 30, tip="Key tolerance (Chebyshev distance)")
        c.body.addWidget(self.w["bg_tol"])
        row = QHBoxLayout()
        self.w["smart_cut"] = QCheckBox("AI segmentation")
        self.w["smart_cut"].setToolTip("Per-frame U²-Net segmentation (CPU, offline). Non-subject pixels → 0.\nMasks cached per source.")
        row.addWidget(self.w["smart_cut"])
        row.addStretch(1)
        self.w["smart_mode"] = QComboBox()
        for key, (_f, _s, _m, _sd, label) in smartcut.MODES.items():
            self.w["smart_mode"].addItem(label, key)
        self.w["smart_mode"].setToolTip("Person: u2net_human_seg · Object: u2netp")
        row.addWidget(self.w["smart_mode"])
        c.body.addLayout(row)
        self.smart_status = QLabel()
        self.smart_status.setObjectName("Subtle")
        self.smart_status.setWordWrap(True)
        c.body.addWidget(self.smart_status)
        self.w["smart_edge"] = SliderRow("Edge", -50, 50, 0, tip="Mask threshold offset (− erode / + dilate)")
        c.body.addWidget(self.w["smart_edge"])
        L.addWidget(c)
        self.clip_cards.append(c)

        # -- framing
        reset_fr = QPushButton("Reset")
        reset_fr.setObjectName("Flat")
        reset_fr.clicked.connect(lambda: self._reset_fields(["fit", "zoom", "pan_x", "pan_y", "rotate", "spin",
                                                             "flip_h", "flip_v"]))
        c = Card("Framing", right_widget=reset_fr)
        row = QHBoxLayout()
        row.setSpacing(0)
        self.fit_btns = {}
        fit_modes = (("fit", "Fit"), ("circle", "Circle"), ("fill", "Fill"), ("stretch", "Stretch"))
        for i, (key, txt) in enumerate(fit_modes):
            bb = QPushButton(txt)
            bb.setCheckable(True)
            bb.setObjectName("SegL" if i == 0 else ("SegR" if i == len(fit_modes) - 1 else "Seg"))
            bb.setToolTip({"fit": "Fit to square", "circle": "Fit diagonal to circle",
                           "fill": "Cover", "stretch": "Non-uniform scale"}[key])
            bb.clicked.connect(lambda _=False, k=key: self._set_field("fit", k, commit=True))
            self.fit_btns[key] = bb
            row.addWidget(bb)
        row.addStretch(1)
        self.w["flip_h"] = QPushButton("⇋ Flip")
        self.w["flip_h"].setCheckable(True)
        self.w["flip_h"].setToolTip("Mirror left / right")
        self.w["flip_v"] = QPushButton("⇵ Flip")
        self.w["flip_v"].setCheckable(True)
        self.w["flip_v"].setToolTip("Upside down")
        row.addSpacing(8)
        row.addWidget(self.w["flip_h"])
        row.addWidget(self.w["flip_v"])
        c.body.addLayout(row)
        self.w["zoom"] = SliderRow("Zoom", 10, 500, 100, 1, 0, "%", tip="Wheel on preview")
        self.w["pan_x"] = SliderRow("Move X", -100, 100, 0, 0.5, 1, "%", tip="Drag on preview")
        self.w["pan_y"] = SliderRow("Move Y", -100, 100, 0, 0.5, 1, "%")
        self.w["rotate"] = SliderRow("Rotate", -180, 180, 0, 1, 0, "°")
        self.w["spin"] = SliderRow("Spin", -360, 360, 0, 5, 0, "°/s", tip="Continuous rotation")
        for k in ("zoom", "pan_x", "pan_y", "rotate", "spin"):
            c.body.addWidget(self.w[k])
        L.addWidget(c)
        self.clip_cards.append(c)

        # -- transitions
        c = Card("Transitions")
        row = QHBoxLayout()
        l2 = QLabel("From previous")
        l2.setObjectName("Subtle")
        l2.setFixedWidth(92)
        row.addWidget(l2)
        self.w["transition"] = QComboBox()
        self.w["transition"].addItem("Cut", "cut")
        self.w["transition"].addItem("Crossfade", "crossfade")
        self.w["transition"].addItem("Dip to black", "black")
        row.addWidget(self.w["transition"], 1)
        c.body.addLayout(row)
        self.w["transition_dur"] = SliderRow("Length", 0.1, 3, 0.5, 0.05, 2, " s")
        self.w["fade_in"] = SliderRow("Fade in", 0, 5, 0, 0.05, 2, " s")
        self.w["fade_out"] = SliderRow("Fade out", 0, 5, 0, 0.05, 2, " s")
        for k in ("transition_dur", "fade_in", "fade_out"):
            c.body.addWidget(self.w[k])
        L.addWidget(c)
        self.clip_cards.append(c)

        # -- audio
        c = Card("Sound")
        self.w["mute"] = QCheckBox("Mute")
        c.body.addWidget(self.w["mute"])
        self.w["volume"] = SliderRow("Volume", 0, 200, 100, 1, 0, "%")
        c.body.addWidget(self.w["volume"])
        note = QLabel("Audio: 32 kHz unsigned 8-bit mono, 1600 B/frame")
        note.setObjectName("Subtle")
        note.setWordWrap(True)
        c.body.addWidget(note)
        L.addWidget(c)
        self.clip_cards.append(c)
        L.addStretch(1)

        # wiring
        timing = {"still_duration", "speed", "repeat", "reverse", "boomerang", "transition", "transition_dur"}
        for key, wdg in self.w.items():
            structural = key in timing
            if isinstance(wdg, SliderRow):
                as_int = key in ("brightness", "contrast", "saturation", "hue", "black_cutoff", "repeat", "volume",
                                 "bg_tol", "smart_edge")
                wdg.changed.connect(lambda v, k=key, s=structural, ai=as_int:
                                    self._set_field(k, int(round(v)) if ai else float(v), structural=s))
                wdg.committed.connect(self.commit)
            elif isinstance(wdg, QCheckBox) or (isinstance(wdg, QPushButton) and wdg.isCheckable()):
                wdg.toggled.connect(lambda v, k=key, s=structural: self._set_field(k, bool(v), structural=s, commit=True))
            elif isinstance(wdg, QComboBox):
                wdg.currentIndexChanged.connect(lambda i, k=key, wd=wdg, s=structural:
                                                self._set_field(k, wd.itemData(i), structural=s, commit=True))
        self._update_dev_info()

    def _build_sd_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("Panel")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(6)
        h = QHBoxLayout()
        t = QLabel("MICRO SD CARD")
        t.setObjectName("CardTitle")
        h.addWidget(t)
        self.sd_dot = QLabel("●")
        h.addWidget(self.sd_dot)
        h.addStretch(1)
        self.sd_combo = QComboBox()
        self.sd_combo.setVisible(False)
        self.sd_combo.currentIndexChanged.connect(lambda _: self.refresh_sd(force=True))
        h.addWidget(self.sd_combo)
        b = QPushButton("⟳")
        b.setObjectName("Flat")
        b.setToolTip("Refresh")
        b.clicked.connect(lambda: self.refresh_sd(force=True))
        h.addWidget(b)
        mg = QPushButton("Manage…")
        mg.setToolTip("SD card manager (Ctrl+M)")
        mg.clicked.connect(lambda: self.open_sd_manager())
        h.addWidget(mg)
        self.sd_eject = QPushButton("⏏")
        self.sd_eject.setObjectName("Flat")
        self.sd_eject.setToolTip("Eject")
        self.sd_eject.clicked.connect(self.eject_sd)
        h.addWidget(self.sd_eject)
        lay.addLayout(h)
        self.sd_status = QLabel()
        self.sd_status.setObjectName("Subtle")
        self.sd_status.setWordWrap(True)
        lay.addWidget(self.sd_status)
        self.sd_list = CardList()
        self.sd_list.setItemDelegate(CardDelegate(self))
        self.sd_list.setMouseTracking(True)
        self.sd_list.itemDoubleClicked.connect(lambda it: self.open_sd_manager(it.data(Qt.UserRole)))
        self.sd_manager = None
        self.sd_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.sd_list.customContextMenuRequested.connect(self._sd_menu)
        self.sd_list.setDragDropMode(QAbstractItemView.DragDrop)
        self.sd_list.setDefaultDropAction(Qt.MoveAction)
        self.sd_list.setAcceptDrops(True)
        self.sd_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.sd_list.model().rowsMoved.connect(self._sd_reordered)
        lay.addWidget(self.sd_list, 1)
        self.sd_order_bar = QFrame()
        self.sd_order_bar.setObjectName("Card")
        ob = QHBoxLayout(self.sd_order_bar)
        ob.setContentsMargins(8, 6, 8, 6)
        self.sd_order_label = QLabel("Order modified")
        self.sd_order_label.setObjectName("Subtle")
        self.sd_order_label.setWordWrap(True)
        ob.addWidget(self.sd_order_label, 1)
        b = QPushButton("Undo")
        b.clicked.connect(lambda: (self.sd_order_bar.setVisible(False), self.refresh_sd(force=True)))
        ob.addWidget(b)
        b = QPushButton("Save order")
        b.setObjectName("Primary")
        b.clicked.connect(self._save_sd_panel_order)
        ob.addWidget(b)
        self.sd_order_bar.setVisible(False)
        lay.addWidget(self.sd_order_bar)
        self.sd_drives = []
        self.sd_files = []
        self._sd_sig = None
        self.sd_timer = QTimer(self)
        self.sd_timer.setInterval(2000)
        self.sd_timer.timeout.connect(self.refresh_sd)
        self.sd_timer.start()
        QTimer.singleShot(300, lambda: self.refresh_sd(force=True))
        return panel

    def current_sd(self):
        i = self.sd_combo.currentIndex()
        if 0 <= i < len(self.sd_drives):
            return self.sd_drives[i]
        return self.sd_drives[0] if self.sd_drives else None

    def open_sd_manager(self, select: str | None = None):
        if self.sd_manager is None:
            self.sd_manager = SdManager(self)
        else:
            self.sd_manager.reload(select)
        if select:
            self.sd_manager.reload(select)
        self.sd_manager.show()
        self.sd_manager.raise_()
        self.sd_manager.activateWindow()

    def refresh_sd(self, force: bool = False, notify_manager: bool = True):
        drives = sdcard.removable_drives()
        sig = tuple(d.root for d in drives)
        prev = tuple(d.root for d in self.sd_drives)
        added = sorted(set(sig) - set(prev))
        new_card = bool(added) and self._sd_sig is not None
        if sig != prev:
            cur = self.current_sd().root if self.current_sd() else None
            self.sd_drives = drives
            self.sd_combo.blockSignals(True)
            self.sd_combo.clear()
            for d in drives:
                self.sd_combo.addItem(d.title(), d.root)
            idx = self.sd_combo.findData(added[0]) if added else (self.sd_combo.findData(cur) if cur else -1)
            self.sd_combo.setCurrentIndex(max(0, idx))
            self.sd_combo.blockSignals(False)
            self.sd_combo.setVisible(len(drives) > 1)
            force = True
        d = self.current_sd()
        if d is None:
            self.sd_files = []
            self.sd_list.clear()
            self.sd_dot.setStyleSheet(f"color: {theme.MUTED};")
            self.sd_eject.setEnabled(False)
            if notify_manager and self.sd_manager is not None and self.sd_manager.isVisible() and self._sd_sig != ():
                self.sd_manager.reload()
            self.sd_status.setText("No removable drive.")
            self._sd_sig = ()
            return
        try:
            names = tuple(sorted((e.name, e.stat().st_size) for e in os.scandir(d.root)))
        except OSError:
            names = ()
        content_sig = (d.root, names)
        if not force and content_sig == self._sd_sig:
            return
        self._sd_sig = content_sig
        if sdcard.recover_reorder(d.root):
            self.msg("Recovered files from interrupted reorder", 12000)
        self.sd_files = sdcard.list_card_files(d.root)
        try:
            import shutil as _sh
            du = _sh.disk_usage(d.root)
            d.free, d.total = du.free, du.total
        except OSError:
            pass
        self.sd_dot.setStyleSheet(f"color: {theme.ACCENT};")
        self.sd_eject.setEnabled(True)
        fan = [f for f in self.sd_files if f.device]
        if fan and d.root not in self._model_asked and self.pref_bool("pref_card_model", True):
            self._model_asked.add(d.root)
            from collections import Counter
            model, cnt = Counter(f.device for f in fan).most_common(1)[0]
            if model != self.settings.device and cnt >= 0.8 * len(fan):
                QTimer.singleShot(200, lambda m=model, n=cnt: self._offer_model_switch(m, n))
        self.sd_status.setText(f"<b style='color:{theme.TEXT}'>{d.title()}</b> · {len(fan)} .bin file{('s' if len(fan) != 1 else '')} · {d.free / 1000000000.0:.1f} / {d.total / 1000000000.0:.1f} GB free")
        self.sd_list.clear()
        self.sd_order_bar.setVisible(False)
        if fan and not sdcard.order_consistent(self.sd_files):
            self.sd_order_label.setText("Name order ≠ directory order.")
            self.sd_order_bar.setVisible(True)
        else:
            self.sd_order_label.setText("Order modified")
        for f in self.sd_files:
            it = QListWidgetItem()
            it.setData(Qt.UserRole, f.path)
            rel = os.path.relpath(f.path, d.root)
            if f.device:
                detail = f"{f.device} · {fmt_time(f.seconds)} · {f.size / 1e6:.1f} MB"
                if f.device != self.settings.device:
                    detail += "  (other model)"
            else:
                detail = f"not a fan video · {f.size / 1e6:.1f} MB"
            num = sum(1 for g in self.sd_files[:self.sd_files.index(f) + 1] if g.device) if f.device else 0
            it.setData(Qt.UserRole + 1, {"name": (f"{num}.  " if num else "") + rel, "detail": detail,
                                         "device": f.device})
            it.setToolTip(f.path + "")
            self.sd_list.addItem(it)
        if notify_manager and self.sd_manager is not None and self.sd_manager.isVisible():
            self.sd_manager.reload()
        if new_card:
            self.msg(f"SD {d.title()}: {len(fan)} .bin files", 10000)

    def save_card_order(self, paths: list[str], parent=None) -> bool:
        """Make the fan play these card videos in this order (numbered names + stored order on the card)."""
        parent = parent or self
        if not paths:
            return False
        plan = sdcard.plan_order(paths)
        lines = "\n".join(f"{i:>2}.  {os.path.basename(b)}" + ("" if os.path.basename(a) == os.path.basename(b)
                                                                else f"     (was {os.path.basename(a)})")
                          for i, (a, b) in enumerate(plan[:16], 1))
        more = f"\n     …and {len(plan) - 16} more" if len(plan) > 16 else ""
        r = QMessageBox.question(parent, "Save play order",
                                 f"New play order:\n\n{lines}{more}\n\nFiles are renamed with NN prefixes and re-linked in directory order (move only, no copy). Apply?")
        if r != QMessageBox.Yes:
            return False
        if self.sd_manager is not None:
            self.sd_manager.stop()
            self.sd_manager.reader = None
        try:
            sdcard.apply_play_order(paths)
        except OSError as e:
            QMessageBox.warning(parent, "Save play order", f"Reorder failed; original names restored.\n\n{e}")
            self.refresh_sd(force=True)
            return False
        self.refresh_sd(force=True)
        self.msg("Play order written", 8000)
        return True

    def _sd_reordered(self, *args):
        self.sd_order_bar.setVisible(True)

    def _save_sd_panel_order(self):
        order = [self.sd_list.item(i).data(Qt.UserRole) for i in range(self.sd_list.count())]
        fan = [p for p in order if any(f.path == p and f.device for f in self.sd_files)]
        if self.save_card_order(fan):
            self.sd_order_bar.setVisible(False)

    def _sd_move(self, d: int):
        row = self.sd_list.currentRow()
        if row < 0:
            return
        new = row + d if d in (-1, 1) else (0 if d < 0 else self.sd_list.count() - 1)
        new = max(0, min(self.sd_list.count() - 1, new))
        if new == row:
            return
        it = self.sd_list.takeItem(row)
        self.sd_list.insertItem(new, it)
        self.sd_list.setCurrentRow(new)
        self._sd_reordered()

    def _offer_model_switch(self, model: str, n: int):
        r = QMessageBox.question(self, APP_NAME, f"Card contents target {model} ({n} files); current device is {self.settings.device}.\n\nSwitch to {model}?")
        if r == QMessageBox.Yes:
            self.device_combo.setCurrentIndex(self.device_combo.findData(model))

    def _sd_menu(self, pos):
        items = self.sd_list.selectedItems()
        if not items:
            return
        paths = [it.data(Qt.UserRole) for it in items]
        m = QMenu(self)
        m.addAction("Open in SD manager", lambda: self.open_sd_manager(paths[0]))
        m.addAction("Move up", lambda: self._sd_move(-1))
        m.addAction("Move down", lambda: self._sd_move(1))
        m.addAction("Move to top", lambda: self._sd_move(-999))
        m.addAction("Move to bottom", lambda: self._sd_move(999))
        m.addAction("Add to playlist", lambda: self.add_paths(paths))
        m.addAction("Copy to PC…", lambda: self.copy_from_sd(paths))
        if len(paths) == 1:
            m.addAction("Rename…", lambda: self.rename_on_sd(paths[0]))
            m.addAction("Show in Explorer",
                        lambda: subprocess.Popen(["explorer", "/select,", os.path.normpath(paths[0])]))
        m.addSeparator()
        m.addAction(f"Delete from card ({len(paths)})…", lambda: self.delete_from_sd(paths))
        m.exec(self.sd_list.mapToGlobal(pos))

    def copy_from_sd(self, paths):
        d = QFileDialog.getExistingDirectory(self, "Copy to…",
                                             self.qs.value("last_export_dir", os.path.expanduser("~")))
        if not d:
            return
        import shutil as _sh
        for p in paths:
            _sh.copy2(p, os.path.join(d, os.path.basename(p)))
        self.msg(f"Copied {len(paths)} file(s) to {d}")

    def rename_on_sd(self, path):
        base = os.path.splitext(os.path.basename(path))[0]
        txt, ok = QInputDialog.getText(self, "Rename", "New name (≤10 bytes recommended):",
                                       text=base)
        if ok and txt.strip():
            new = os.path.join(os.path.dirname(path), exporter.safe_name(txt.strip(), False) + ".bin")
            if os.path.exists(new):
                QMessageBox.warning(self, APP_NAME, "Name already exists.")
                return
            os.rename(path, new)
            self.refresh_sd(force=True)

    def delete_from_sd(self, paths):
        names = "\n".join(os.path.basename(p) for p in paths[:12])
        r = QMessageBox.warning(self, APP_NAME,
                                f"Permanently delete {len(paths)} file(s)?\n\n{names}", QMessageBox.Yes | QMessageBox.Cancel,
                                QMessageBox.Cancel)
        if r != QMessageBox.Yes:
            return
        for p in paths:
            try:
                os.remove(p)
            except OSError as e:
                QMessageBox.warning(self, APP_NAME, f"Couldn't delete {os.path.basename(p)}:\n{e}")
        self.refresh_sd(force=True)

    def eject_sd(self):
        d = self.current_sd()
        if not d:
            return
        if d.label == "TEST CARD":
            self.msg("Test card can't be ejected")
            return
        sdcard.eject(d.root)
        QTimer.singleShot(1500, lambda: self.refresh_sd(force=True))
        self.msg(f"Ejecting {d.letter}…")

    def _external_drop(self, md, row):
        if md.hasUrls() and all(u.isLocalFile() for u in md.urls()):
            self._insert_at = row
            try:
                self.add_paths([u.toLocalFile() for u in md.urls()])
            finally:
                self._insert_at = None
        else:
            self._handle_mime(md, "drop")

    def _build_menu(self):
        mb = self.menuBar()

        def act(menu, text, fn, sc=None, tip=None):
            a = QAction(text, self)
            if sc:
                a.setShortcut(QKeySequence(sc))
            a.triggered.connect(fn)
            menu.addAction(a)
            return a

        m = mb.addMenu("&File")
        act(m, "New project", self.new_project, "Ctrl+N")
        act(m, "Open project…", self.open_project, "Ctrl+Shift+O")
        self.recent_menu = m.addMenu("Open recent")
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        act(m, "Save project", self.save_project, "Ctrl+S")
        act(m, "Save project as…", lambda: self.save_project(as_new=True), "Ctrl+Shift+S")
        m.addSeparator()
        act(m, "Add media…", self.add_media_dialog, "Ctrl+O")
        act(m, "Paste", self.paste, "Ctrl+V")
        act(m, "Add from link…", self.add_from_link)
        act(m, "Effects…", self.open_effects, "Ctrl+L")
        act(m, "Batch encode…", lambda: self.quick_convert(), "Ctrl+Shift+Q")
        act(m, "Open .bin file…", self.open_bin)
        act(m, "SD card manager…", lambda: self.open_sd_manager(), "Ctrl+M")
        m.addSeparator()
        act(m, "Export .bin…", lambda: self.export("bin"), "Ctrl+E")
        act(m, "Encode one .bin per clip…", lambda: self.export("bin", each=True))
        act(m, "Export MP4…", lambda: self.export("mp4"), "Ctrl+Shift+E")
        act(m, "Write test patterns…", self.make_tests)
        m.addSeparator()
        act(m, "Preferences…", lambda: PreferencesDialog(self).exec(), "Ctrl+,")
        act(m, "Open app folder", lambda: os.startfile(media.app_dir()))
        act(m, "Quit", self.close, "Ctrl+Q")
        m = mb.addMenu("&Edit")
        act(m, "Undo", self.undo, "Ctrl+Z")
        act(m, "Redo", self.redo, "Ctrl+Y")
        m.addSeparator()
        act(m, "Duplicate clip", self.duplicate_clip, "Ctrl+D")
        act(m, "Rename clip", self.rename_clip, "F2")
        act(m, "Remove clip", self.delete_clip, "Delete")
        act(m, "Move clip up", lambda: self.move_clip(-1), "Alt+Up")
        act(m, "Move clip down", lambda: self.move_clip(1), "Alt+Down")
        m.addSeparator()
        act(m, "Copy look", self.copy_look, "Ctrl+Shift+C")
        act(m, "Paste look", self.paste_look, "Ctrl+Shift+V")
        act(m, "Apply look to all", self.apply_look_to_all)
        act(m, "Use this clip's look for new clips", self.set_default_look)
        m.addSeparator()
        act(m, "Clear timeline", self.clear_playlist, "Ctrl+Shift+Delete")
        act(m, "Crossfade between all clips", lambda: self.set_all_transitions("crossfade"))
        act(m, "Cut between all clips", lambda: self.set_all_transitions("cut"))
        m = mb.addMenu("&Play")
        act(m, "Play / pause", self.toggle_play, "Space")
        act(m, "Previous frame", lambda: self.step(-1), ",")
        act(m, "Next frame", lambda: self.step(1), ".")
        act(m, "Go to start", lambda: self.seek(0), "Home")
        act(m, "Go to end", lambda: self.seek(self.tl.total - 1), "End")
        act(m, "Set in point", self.set_in_here, "I")
        act(m, "Set out point", self.set_out_here, "O")
        act(m, "Toggle LED sim", lambda: self._set_view(not self.fan_view), "V")
        m = mb.addMenu("&Help")
        act(m, "Device reference", self.show_fan_guide)
        act(m, "Keyboard shortcuts", lambda: ShortcutsDialog(self).exec())
        act(m, "About", self.about)

    def _build_shortcuts(self):
        pass

    # ================================================================ helpers
    def current_index(self) -> int:
        return self.list.currentRow()

    def current_clip(self) -> Clip | None:
        i = self.current_index()
        return self.clips[i] if 0 <= i < len(self.clips) else None

    def device(self) -> ff.Device:
        return ff.DEVICE_BY_NAME.get(self.settings.device, ff.DEFAULT_DEVICE)

    def msg(self, text: str, ms: int = 6000):
        self.sb_msg.setText(text)
        QTimer.singleShot(ms, lambda: self.sb_msg.setText("") if self.sb_msg.text() == text else None)

    def _clip_color(self, clip: Clip) -> str:
        if clip.uid not in self.clip_colors:
            self.clip_colors[clip.uid] = theme.CLIP_COLORS[self.color_idx % len(theme.CLIP_COLORS)]
            self.color_idx += 1
        return self.clip_colors[clip.uid]

    def _update_title(self):
        name = os.path.basename(self.project_path) if self.project_path else "Untitled"
        self.setWindowTitle(f"{name}{' •' if self.dirty else ''} — {APP_NAME}")

    def project_name(self) -> str:
        if self.project_path:
            return os.path.splitext(os.path.basename(self.project_path))[0]
        if len(self.clips) == 1:
            return self.clips[0].name
        return "playlist"

    # ================================================================ undo
    def _snapshot(self) -> str:
        return json.dumps({"clips": [c.to_dict() for c in self.clips],
                           "settings": self.settings.__dict__}, sort_keys=True)

    def _push_undo(self, initial=False):
        snap = self._snapshot()
        if self.undo_stack and self.undo_stack[-1] == snap:
            return
        self.undo_stack.append(snap)
        if len(self.undo_stack) > 200:
            self.undo_stack.pop(0)
        self.redo_stack.clear()
        if not initial:
            self.dirty = True
            self._update_title()

    def commit(self):
        self._push_undo()

    def _restore(self, snap: str):
        d = json.loads(snap)
        row = self.current_index()
        self.clips = [Clip.from_dict(c) for c in d["clips"]]
        for k, v in d["settings"].items():
            setattr(self.settings, k, v)
        self._ensure_sources()
        self._refresh_list(select=min(row, len(self.clips) - 1))
        self._load_fan_settings_ui()
        self.rebuild()
        self.dirty = True
        self._update_title()

    def undo(self):
        if len(self.undo_stack) < 2:
            self.msg("Nothing to undo")
            return
        self.redo_stack.append(self.undo_stack.pop())
        self._restore(self.undo_stack[-1])
        self.msg("Undo")

    def redo(self):
        if not self.redo_stack:
            self.msg("Nothing to redo")
            return
        snap = self.redo_stack.pop()
        self.undo_stack.append(snap)
        self._restore(snap)
        self.msg("Redo")

    # ================================================================ media import
    def _ensure_sources(self):
        for c in self.clips:
            if c.source_path not in self.sources:
                self._start_import(c.source_path)

    def _start_import(self, path: str) -> media.MediaSource | None:
        kind = media.kind_for_path(path)
        if kind is None:
            return None
        src = media.MediaSource(path, kind)
        self.sources[path] = src
        self.pool.start(_ImportTask(src, self.sig))
        return src

    def add_paths(self, paths: list[str], select_new=True):
        added = 0
        bad = []
        insert_at = self.current_index() + 1 if self.current_index() >= 0 else len(self.clips)
        if getattr(self, "_insert_at", None) is not None:
            insert_at = max(0, min(len(self.clips), self._insert_at))
        first_new = insert_at
        for p in paths:
            p = os.path.normpath(p)
            if os.path.isdir(p):
                inner = sorted(os.path.join(p, f) for f in os.listdir(p) if media.kind_for_path(f))
                self.add_paths(inner, select_new=False)
                continue
            if p.lower().endswith(".hfp"):
                self.open_project(p)
                return
            kind = media.kind_for_path(p)
            if kind is None or not os.path.isfile(p):
                bad.append(os.path.basename(p))
                continue
            if p not in self.sources or self.sources[p].error:
                self._start_import(p)
            src = self.sources[p]
            clip = self.make_clip(p, src if src.ready else None)
            self.clips.insert(insert_at, clip)
            insert_at += 1
            added += 1
        if added:
            self._refresh_list(select=first_new if select_new else None)
            self.rebuild()
            self.commit()
            self.msg(f"Added {added} item{'s' if added != 1 else ''}")
            if self.pref_bool("pref_autoplay", False) and added == len(self.clips) and not self.playing:
                QTimer.singleShot(400, lambda: (not self.playing) and self.toggle_play())
        if bad:
            QMessageBox.warning(self, APP_NAME, "These files can't be used:\n" + "\n".join(bad[:10]))

    # ---- preferences helpers
    def pref_bool(self, key: str, default: bool) -> bool:
        v = self.qs.value(key, None)
        return default if v is None else str(v).lower() == "true"

    def pref_float(self, key: str, default: float) -> float:
        try:
            return float(self.qs.value(key, default))
        except (TypeError, ValueError):
            return default

    def default_look(self) -> dict:
        try:
            d = json.loads(self.qs.value("default_look", "") or "{}")
            return {k: v for k, v in d.items() if k in LOOK_KEYS}
        except ValueError:
            return {}

    def make_clip(self, path: str, src: media.MediaSource | None) -> Clip:
        """A new clip with the user's defaults; auto-loop / background removal happen once the media is loaded."""
        clip = Clip(source_path=path, name=os.path.splitext(os.path.basename(path))[0][:40])
        clip.still_duration = self.pref_float("pref_still", 5.0)
        clip.transition = self.qs.value("pref_transition", "cut") or "cut"
        for k, v in self.default_look().items():
            setattr(clip, k, v)
        kind = media.kind_for_path(path)
        clip._auto_loop = kind == "anim"
        clip._auto_bg = kind in ("image", "anim", "video") and not clip.bg_remove
        if src is not None and src.ready:
            self._apply_auto_loop(clip, src)
            self._apply_auto_bg(clip, src)
        return clip

    def _apply_auto_loop(self, clip: Clip, src: media.MediaSource):
        if getattr(clip, "_auto_loop", False) and src.ready and src.kind == "anim":
            clip._auto_loop = False
            min_s = self.pref_float("pref_gif_min", MIN_GIF_SECONDS)
            if min_s > 0 and clip.repeat == 1 and src.duration > 0 and src.duration < min_s:
                clip.repeat = int(math.ceil(min_s / src.duration))

    def _apply_auto_bg(self, clip: Clip, src: media.MediaSource) -> bool:
        if not getattr(clip, "_auto_bg", False) or not src.ready:
            return False
        clip._auto_bg = False
        if src.bg_suggest and self.pref_bool("pref_auto_bg", True):
            clip.bg_remove = True
            clip.bg_color = src.bg_suggest
            return True
        return False

    def _on_import_progress(self, path: str):
        for i, c in enumerate(self.clips):
            if c.source_path == path:
                self._update_item(i)

    def _on_import_done(self, path: str):
        src = self.sources.get(path)
        if src is None:
            return
        for c in self.clips:
            if c.source_path == path:
                self._apply_auto_loop(c, src)
                if self._apply_auto_bg(c, src):
                    self.msg(f"Auto-keyed {src.bg_suggest} on '{c.name}'", 12000)
        if src.error:
            self.msg(f"Couldn't import {os.path.basename(path)}: {src.error}", 10000)
        if src.kind == "bin" and src.ready:
            dev = getattr(src, "bin_device", None)
            if dev and dev.name != self.settings.device:
                r = QMessageBox.question(self, APP_NAME,
                                         f"{os.path.basename(path)}: device {dev.name}.\nSwitch device to {dev.name}?")
                if r == QMessageBox.Yes:
                    self.device_combo.setCurrentIndex(self.device_combo.findData(dev.name))
        self._refresh_list(select=self.current_index())
        self.rebuild()
        if self.undo_stack:
            self.undo_stack[-1] = self._snapshot()   # auto-loop is not an undo step

    # ================================================================ paste / drop / links
    def paste(self):
        self._handle_mime(QApplication.clipboard().mimeData(), "clipboard")

    def _handle_mime(self, md, where: str):
        if md is None:
            return
        # 1) an <img> in copied HTML (browsers): download the original so GIFs stay animated
        if md.hasHtml():
            m = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', md.html(), re.I)
            if m and m.group(1).startswith("http"):
                url = htmlmod.unescape(m.group(1))
                self._download([url])
                return
        # 2) raw GIF bytes on the clipboard
        for fmt in md.formats():
            if "gif" in fmt.lower():
                data = bytes(md.data(fmt))
                if data[:3] == b"GIF":
                    self.add_paths([media.save_pasted_bytes(data, ".gif")])
                    return
        # 3) files / links
        if md.hasUrls():
            local = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
            remote = [u.toString() for u in md.urls() if not u.isLocalFile() and u.scheme().startswith("http")]
            if local:
                self.add_paths(local)
            if remote:
                self._download(remote)
            if local or remote:
                return
        # 4) text: a path or a link
        if md.hasText():
            lines = [t.strip().strip('"') for t in md.text().splitlines() if t.strip()]
            urls = [t for t in lines if re.match(r"https?://", t)]
            paths = [t for t in lines if os.path.exists(t)]
            if paths:
                self.add_paths(paths)
                return
            if urls:
                self._download(urls)
                return
        # 5) a plain picture
        if md.hasImage():
            img = QImage(md.imageData())
            if not img.isNull():
                self.add_paths([media.save_pasted_image(img)])
                return
        self.msg(f"No usable data in {where}.")

    def _download(self, urls: list[str]):
        self.msg(f"Downloading {len(urls)} link{'s' if len(urls) > 1 else ''}…", 60000)

        def work():
            out, errs = [], []
            for u in urls:
                try:
                    out.append(media.download_url(u))
                except Exception as e:  # noqa: BLE001
                    errs.append(f"{u[:60]}: {e}")
            self.sig.downloaded.emit(out, "\n".join(errs))
        threading.Thread(target=work, daemon=True).start()

    def _on_downloaded(self, paths: list, errs: str):
        if paths:
            self.add_paths(paths)
        if errs:
            QMessageBox.warning(self, APP_NAME, "Download failed:\n\n" + errs)

    def add_from_link(self):
        txt, ok = QInputDialog.getText(self, "Add from link", "URL:")
        if ok and txt.strip():
            self._download([txt.strip()])

    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md.hasUrls() or md.hasImage() or md.hasText() or md.hasHtml():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self._handle_mime(e.mimeData(), "drop")
        e.acceptProposedAction()

    def add_media_dialog(self):
        last = self.qs.value("last_media_dir", os.path.expanduser("~"))
        paths, _ = QFileDialog.getOpenFileNames(self, "Add GIFs, videos and pictures", last, MEDIA_FILTER)
        if paths:
            self.qs.setValue("last_media_dir", os.path.dirname(paths[0]))
            self.add_paths(paths)

    def open_bin(self):
        last = self.qs.value("last_bin_dir", os.path.expanduser("~"))
        path, _ = QFileDialog.getOpenFileName(self, "Open a fan .bin file", last, "Fan .bin (*.bin)")
        if path:
            self.qs.setValue("last_bin_dir", os.path.dirname(path))
            try:
                dev, _, n = ff.read_bin_info(path)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, APP_NAME, f"Invalid .bin:\n\n{e}")
                return
            self.add_paths([path])
            self.msg(f"{os.path.basename(path)}: {dev.name}, {n} frames ({fmt_time(n / ff.FPS)})", 12000)

    # ================================================================ playlist list
    def _item_info(self, i: int) -> dict:
        c = self.clips[i]
        src = self.sources.get(c.source_path)
        info = {"name": c.name or "Untitled", "color": self._clip_color(c)}
        if src is None:
            info["error"] = "file missing"
            return info
        if src.thumb is not None:
            if getattr(src, "_qthumb", None) is None:
                src._qthumb = pil_to_qimage(src.thumb)
            info["thumb"] = src._qthumb
        if src.error:
            info["error"] = src.error
        elif not src.ready:
            info["loading"] = True
            info["progress"] = src.progress
        else:
            kind = {"image": "Picture", "anim": "GIF", "video": "Video", "bin": "Fan .bin"}[src.kind]
            seg = self.tl.segments[i] if i < len(self.tl.segments) else None
            dur = seg.length / ff.FPS if seg else 0
            info["detail"] = f"{kind}  ·  {fmt_time(dur)}"
            tags = []
            if c.repeat > 1:
                tags.append(f"×{c.repeat}")
            if abs(c.speed - 1) > 1e-6:
                tags.append(f"{c.speed:g}× speed")
            if c.reverse:
                tags.append("reverse")
            if c.boomerang:
                tags.append("boomerang")
            if c.spin:
                tags.append("spin")
            if c.transition != "cut" and i > 0:
                tags.append({"crossfade": "crossfade", "black": "fade"}[c.transition])
            if src.has_alpha:
                tags.append("black bg")
            if c.bg_remove:
                tags.append("bg removed")
            if c.smart_cut and seg is not None:
                pct = smartcut.progress_of(src, seg.seq, c.smart_mode)
                tags.append("AI cut-out" if pct >= 1 else f"AI {int(pct * 100)}%")
            info["tags"] = "  ".join(tags)
        return info

    def _refresh_list(self, select: int | None = None):
        self.list.blockSignals(True)
        self.list.clear()
        for i in range(len(self.clips)):
            it = QListWidgetItem()
            it.setData(Qt.UserRole + 1, self._item_info(i))
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled)
            self.list.addItem(it)
        self.list.blockSignals(False)
        if select is not None and 0 <= select < len(self.clips):
            self.list.setCurrentRow(select)
        elif self.clips and self.list.currentRow() < 0:
            self.list.setCurrentRow(0)
        self.empty_hint.setVisible(not self.clips)
        self.count_label.setText(str(len(self.clips)))
        self._load_inspector()

    def _update_item(self, i: int):
        it = self.list.item(i)
        if it is not None:
            it.setData(Qt.UserRole + 1, self._item_info(i))

    def _rows_moved(self, parent, start, end, dest, row):
        if row > start:
            row -= 1
        c = self.clips.pop(start)
        self.clips.insert(row, c)
        QTimer.singleShot(0, lambda: (self._refresh_list(select=row), self.rebuild(), self.commit()))

    def _selection_changed(self, row: int):
        self._load_inspector()
        if 0 <= row < len(self.tl.segments) and not self.playing:
            seg = self.tl.segments[row]
            if not (seg.start <= self.frame < seg.end):
                self.seek(seg.start)
        self._update_timebar()

    def _list_menu(self, pos):
        i = self.list.indexAt(pos).row()
        if i < 0:
            m = QMenu(self)
            m.addAction("Add media…", self.add_media_dialog)
            m.addAction("Paste", self.paste)
            m.exec(self.list.mapToGlobal(pos))
            return
        self.list.setCurrentRow(i)
        m = QMenu(self)
        m.addAction("Rename…", self.rename_clip)
        m.addAction("Duplicate", self.duplicate_clip)
        m.addAction("Move up", lambda: self.move_clip(-1))
        m.addAction("Move down", lambda: self.move_clip(1))
        m.addSeparator()
        m.addAction("Export this clip as .bin…", lambda: self.export("bin", only_selected=True))
        m.addAction("Show file in Explorer", self.reveal_clip)
        m.addSeparator()
        m.addAction("Remove", self.delete_clip)
        m.exec(self.list.mapToGlobal(pos))

    def reveal_clip(self):
        c = self.current_clip()
        if c and os.path.exists(c.source_path):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(c.source_path)])

    def rename_clip(self):
        c = self.current_clip()
        if not c:
            return
        txt, ok = QInputDialog.getText(self, "Rename clip", "Name:", text=c.name)
        if ok:
            c.name = txt.strip()
            self._refresh_list(select=self.current_index())
            self.rebuild()
            self.commit()

    def duplicate_clip(self):
        i = self.current_index()
        if i < 0:
            return
        c = Clip.from_dict(self.clips[i].to_dict())
        import uuid
        c.uid = uuid.uuid4().hex[:10]
        self.clips.insert(i + 1, c)
        self._refresh_list(select=i + 1)
        self.rebuild()
        self.commit()

    def _queue_smart(self):
        """Start (or extend) AI analysis for every clip that uses the smart cut-out."""
        for src, idx, mode in self.tl.smart_jobs():
            if not smartcut.available(mode):
                continue
            if mode not in getattr(src, "_mask_loaded", set()):
                smartcut.load_cache(src, mode)
                src._mask_loaded = getattr(src, "_mask_loaded", set()) | {mode}
            todo = smartcut.missing(src, idx, mode)
            if todo:
                self.mask_worker.request(src, todo, mode)

    def _update_smart_status(self):
        c = self.current_clip()
        if c is None:
            return
        i = self.current_index()
        seg = self.tl.segments[i] if 0 <= i < len(self.tl.segments) else None
        src = self.sources.get(c.source_path)
        if not smartcut.available(c.smart_mode):
            self.smart_status.setText("Models missing (./models).")
        elif not c.smart_cut:
            self.smart_status.setText("U²-Net segmentation, CPU (onnxruntime).")
        elif seg is None or src is None or not src.ready:
            self.smart_status.setText("Waiting for import…")
        else:
            pct = smartcut.progress_of(src, seg.seq, c.smart_mode)
            if pct >= 1:
                self.smart_status.setText(f"<span style='color:{theme.ACCENT}'>✔ Masks ready</span>")
            else:
                self.smart_status.setText(f"Segmenting… {int(pct * 100)}%")

    def _on_mask_progress(self, path, mode, n, t):
        if n % 4 == 0 or n == t:
            for i, c in enumerate(self.clips):
                if c.source_path == path:
                    self._update_item(i)
            c = self.current_clip()
            if c and c.source_path == path:
                self._update_smart_status()
            if not self.playing:
                self.request_render()

    def _on_mask_done(self, path, mode):
        for i, c in enumerate(self.clips):
            if c.source_path == path:
                self._update_item(i)
        self._update_smart_status()
        self.request_render()
        self._queue_smart()          # trims may have changed meanwhile

    def _prune_sources(self):
        """Stop importing media that no clip uses any more."""
        used = {c.source_path for c in self.clips}
        for path, src in list(self.sources.items()):
            if path not in used and not src.ready and not src.error:
                src.cancelled = True
                del self.sources[path]

    def clear_playlist(self):
        if not self.clips:
            return
        r = QMessageBox.question(self, APP_NAME, f"Clear all {len(self.clips)} clips? (undoable)")
        if r != QMessageBox.Yes:
            return
        self.clips = []
        self._prune_sources()
        self.frame = 0
        self._refresh_list()
        self.rebuild()
        self.commit()

    # ---- looks
    def _look_of(self, c: Clip) -> dict:
        return {k: getattr(c, k) for k in LOOK_KEYS}

    def copy_look(self):
        c = self.current_clip()
        if c:
            self._look_clipboard = self._look_of(c)
            self.msg("Look copied")

    def paste_look(self):
        c = self.current_clip()
        if not c or not self._look_clipboard:
            self.msg("Look clipboard empty (Ctrl+Shift+C)")
            return
        for k, v in self._look_clipboard.items():
            setattr(c, k, v)
        self._load_inspector()
        self.rebuild()
        self.commit()
        self.msg("Look pasted")

    def set_default_look(self):
        c = self.current_clip()
        if not c:
            return
        look = self._look_of(c)
        look.pop("bg_color", None)       # background colour is per-file
        look.pop("bg_remove", None)
        look.pop("smart_cut", None)
        self.qs.setValue("default_look", json.dumps(look))
        self.msg("Default look set")

    # ---- background removal UI
    def _pick_bg_color(self):
        c = self.current_clip()
        if not c:
            return
        col = QColorDialog.getColor(QColor(c.bg_color), self, "Background colour to remove")
        if col.isValid():
            c.bg_color = col.name()
            c.bg_remove = True
            self._load_inspector()
            self.request_render()
            self.commit()

    def _detect_bg(self):
        c = self.current_clip()
        src = self.sources.get(c.source_path) if c else None
        if not src or not src.ready:
            return
        found = media.detect_solid_background(src)
        if not found:
            QMessageBox.information(self, APP_NAME, "No uniform border colour detected.")
            return
        c.bg_color = found
        c.bg_remove = True
        self._load_inspector()
        self.request_render()
        self.commit()
        self.msg(f"Key colour {found}")

    def delete_clip(self):
        i = self.current_index()
        if i < 0:
            return
        self.clips.pop(i)
        self._prune_sources()
        self._refresh_list(select=min(i, len(self.clips) - 1))
        self.rebuild()
        self.commit()

    def move_clip(self, d: int):
        i = self.current_index()
        j = i + d
        if i < 0 or not (0 <= j < len(self.clips)):
            return
        self.clips[i], self.clips[j] = self.clips[j], self.clips[i]
        self._refresh_list(select=j)
        self.rebuild()
        self.commit()

    def apply_look_to_all(self):
        c = self.current_clip()
        if not c:
            return
        keys = ["brightness", "contrast", "saturation", "hue", "black_cutoff", "keep_black", "fit", "zoom",
                "pan_x", "pan_y", "rotate", "spin", "flip_h", "flip_v"]
        for o in self.clips:
            for k in keys:
                setattr(o, k, getattr(c, k))
        self.rebuild()
        self.commit()
        self.msg("Look copied to every clip")

    def set_all_transitions(self, kind: str):
        for c in self.clips:
            c.transition = kind
        self._load_inspector()
        self.rebuild()
        self.commit()

    # ================================================================ inspector
    def _load_fan_settings_ui(self):
        self._loading_ui = True
        self.device_combo.setCurrentIndex(self.device_combo.findData(self.settings.device))
        self.smooth_cb.setChecked(self.settings.smooth)
        self.gamma_cb.setChecked(self.settings.gamma)
        self.master.set_value(self.settings.master_brightness)
        self._loading_ui = False
        self._update_dev_info()

    def _update_dev_info(self):
        d = self.device()
        colors = (2 ** d.bits) ** 3
        self.dev_info.setText(f"<b style='color:{theme.TEXT}'>{d.name}</b> · {d.cols} LEDs per arm · "
                              f"{d.rows} spokes · {d.bits}-bit colour ({colors:,} colours) · 20 fps")
        self.preview.round = d.rotate
        self.sb_dev.setText(f"{d.name}")

    def _load_inspector(self):
        c = self.current_clip()
        for card in self.clip_cards:
            card.setEnabled(c is not None)
        if c is None:
            self.clip_info.setText("No clip selected.")
            return
        self._loading_ui = True
        src = self.sources.get(c.source_path)
        self.name_edit.setText(c.name)
        for key, wdg in self.w.items():
            v = getattr(c, key)
            if isinstance(wdg, SliderRow):
                wdg.set_value(float(v))
            elif isinstance(wdg, (QCheckBox, QPushButton)):
                wdg.setChecked(bool(v))
            elif isinstance(wdg, QComboBox):
                wdg.setCurrentIndex(max(0, wdg.findData(v)))
        for k, b in self.fit_btns.items():
            b.setChecked(c.fit == k)
        self.w["smart_edge"].setEnabled(c.smart_cut)
        self.bg_swatch.setStyleSheet(f"QPushButton {{ background: {c.bg_color}; border: 2px solid {theme.BORDER}; "
                                     "border-radius: 8px; min-width: 30px; max-width: 30px; }")
        self.w["bg_tol"].setEnabled(c.bg_remove)
        still = bool(src and src.ready and (src.is_still or src.frame_count <= 1))
        self.w["still_duration"].setVisible(still or (src is not None and not src.ready))
        for wdg in self.trim_widgets:
            wdg.setEnabled(bool(src and src.ready and not still))
        for k in ("speed", "reverse", "boomerang"):
            self.w[k].setEnabled(not still)
        first = self.current_index() == 0
        self.w["transition"].setEnabled(not first)
        self.w["transition_dur"].setEnabled(not first and c.transition != "cut")
        if src and src.ready:
            n = src.frame_count
            a = int(round(c.trim_in * ff.FPS))
            b = n if c.trim_out < 0 else int(round(c.trim_out * ff.FPS))
            self.range.set_range(max(1, n), a, b)
            for sp in (self.in_spin, self.out_spin):
                sp.blockSignals(True)
                sp.setRange(0, n / ff.FPS)
            self.in_spin.setValue(a / ff.FPS)
            self.out_spin.setValue(min(n, b) / ff.FPS)
            for sp in (self.in_spin, self.out_spin):
                sp.blockSignals(False)
            kind = {"image": "Picture", "anim": "GIF (20 fps, alpha → #000)", "video": "Video",
                    "bin": "Fan .bin"}[src.kind]
            extra = f" · original {src.native_fps:.0f} fps" if src.native_fps else ""
            snd = " · has sound" if src.audio is not None else ""
            self.clip_info.setText(f"{kind} · {src.size[0]}×{src.size[1]}{extra}"
                                   + (f" · {fmt_time(src.duration)} long" if not still else "") + snd)
        elif src and src.error:
            self.clip_info.setText(f"<span style='color:{theme.DANGER}'>Error: {src.error}</span>")
        else:
            self.clip_info.setText("Importing…")
        self._update_len_label()
        self._update_smart_status()
        self._loading_ui = False

    def _update_len_label(self):
        i = self.current_index()
        if 0 <= i < len(self.tl.segments):
            s = self.tl.segments[i]
            self.len_label.setText(f"Output: {fmt_time(s.length / ff.FPS)} · {s.length} frames")

    def _set_field(self, key, value, structural=False, commit=False):
        if self._loading_ui:
            return
        c = self.current_clip()
        if c is None:
            return
        setattr(c, key, value)
        if key == "fit":
            for k, b in self.fit_btns.items():
                b.setChecked(value == k)
        if key == "transition":
            self.w["transition_dur"].setEnabled(value != "cut")
        if key == "bg_remove":
            self.w["bg_tol"].setEnabled(bool(value))
        if key in ("smart_cut", "smart_mode"):
            if key == "smart_cut" and value and not smartcut.available(c.smart_mode):
                QMessageBox.warning(self, APP_NAME, "Models missing (./models).")
            self.w["smart_edge"].setEnabled(c.smart_cut)
            self._queue_smart()
            self._update_smart_status()
        if structural:
            self.rebuild_timer.start()
        else:
            self.request_render()
        self._update_item(self.current_index())
        if commit:
            self.commit()

    def _reset_fields(self, keys):
        c = self.current_clip()
        if not c:
            return
        d = Clip(source_path="")
        for k in keys:
            setattr(c, k, getattr(d, k))
        self._load_inspector()
        self.request_render()
        self.commit()

    def _name_edited(self):
        c = self.current_clip()
        if c and c.name != self.name_edit.text().strip():
            c.name = self.name_edit.text().strip()
            self._update_item(self.current_index())
            self._update_timebar()
            self.commit()

    def _range_changed(self, lo, hi):
        if self._loading_ui:
            return
        c = self.current_clip()
        src = self.sources.get(c.source_path) if c else None
        if not c or not src:
            return
        c.trim_in = lo / ff.FPS
        c.trim_out = -1.0 if hi >= src.frame_count else hi / ff.FPS
        self._loading_ui = True
        self.in_spin.setValue(lo / ff.FPS)
        self.out_spin.setValue(hi / ff.FPS)
        self._loading_ui = False
        self.rebuild_timer.start()

    def _range_handle_moved(self, f):
        """While dragging a trim handle, show that source frame in the preview."""
        c = self.current_clip()
        if c is None:
            return
        self._scrub_source_frame = (c, f)
        self.request_render()

    def _trim_spin_changed(self, _v):
        if self._loading_ui:
            return
        c = self.current_clip()
        src = self.sources.get(c.source_path) if c else None
        if not c or not src:
            return
        a = self.in_spin.value()
        b = self.out_spin.value()
        if b <= a:
            b = min(src.duration, a + 1 / ff.FPS)
        c.trim_in = a
        c.trim_out = -1.0 if b >= src.duration - 1e-6 else b
        self.range.set_range(src.frame_count, int(round(a * ff.FPS)), int(round(b * ff.FPS)))
        self.rebuild()
        self.commit()

    def _playhead_source_frame(self, c: Clip) -> int | None:
        i = self.clips.index(c)
        if i >= len(self.tl.segments):
            return None
        s = self.tl.segments[i]
        if not (s.start <= self.frame < s.end):
            return None
        return int(s.seq[self.frame - s.start])

    def set_in_here(self):
        c = self.current_clip()
        if not c:
            return
        f = self._playhead_source_frame(c)
        if f is None:
            self.msg("Playhead outside selected clip")
            return
        c.trim_in = f / ff.FPS
        if c.trim_out >= 0 and c.trim_out <= c.trim_in:
            c.trim_out = -1.0
        self._load_inspector()
        self.rebuild()
        self.commit()

    def set_out_here(self):
        c = self.current_clip()
        if not c:
            return
        f = self._playhead_source_frame(c)
        if f is None:
            self.msg("Playhead outside selected clip")
            return
        c.trim_out = (f + 1) / ff.FPS
        if c.trim_out <= c.trim_in:
            c.trim_in = 0.0
        self._load_inspector()
        self.rebuild()
        self.commit()

    def _pan_by(self, dx, dy):
        c = self._clip_at_playhead_or_selected()
        if not c:
            return
        c.pan_x = max(-100.0, min(100.0, c.pan_x + dx))
        c.pan_y = max(-100.0, min(100.0, c.pan_y + dy))
        if c is self.current_clip():
            self._loading_ui = True
            self.w["pan_x"].set_value(c.pan_x)
            self.w["pan_y"].set_value(c.pan_y)
            self._loading_ui = False
        self.request_render()

    def _zoom_by(self, f):
        c = self._clip_at_playhead_or_selected()
        if not c:
            return
        c.zoom = max(10.0, min(500.0, c.zoom * f))
        if c is self.current_clip():
            self._loading_ui = True
            self.w["zoom"].set_value(c.zoom)
            self._loading_ui = False
        self.request_render()
        self._zoom_commit = getattr(self, "_zoom_commit", None) or QTimer(self)
        self._zoom_commit.setSingleShot(True)
        self._zoom_commit.setInterval(500)
        try:
            self._zoom_commit.timeout.disconnect()
        except Exception:  # noqa: BLE001
            pass
        self._zoom_commit.timeout.connect(self.commit)
        self._zoom_commit.start()

    def _clip_at_playhead_or_selected(self) -> Clip | None:
        c = self.current_clip()
        segs = self.tl.segment_at(self.frame)
        if c is not None and any(s.clip is c for s in segs):
            return c
        if segs:
            i = self.tl.index_of(segs[-1].clip)
            self.list.setCurrentRow(i)
            return segs[-1].clip
        return c

    def _fan_setting_changed(self, *_):
        if self._loading_ui:
            return
        self.settings.smooth = self.smooth_cb.isChecked()
        self.settings.gamma = self.gamma_cb.isChecked()
        self.settings.master_brightness = int(self.master.value())
        self.qs.setValue("smooth", "true" if self.settings.smooth else "false")
        self.qs.setValue("gamma", "true" if self.settings.gamma else "false")
        self.request_render()
        if self.sender() in (self.smooth_cb, self.gamma_cb):
            self.commit()

    def _device_changed(self, idx):
        name = self.device_combo.itemData(idx)
        if not name or self._loading_ui:
            return
        self.settings.device = name
        self.qs.setValue("device", name)
        self._update_dev_info()
        self.rebuild()
        self.commit()

    def _set_view(self, fan: bool):
        self.fan_view = fan
        self.fan_btn.setChecked(fan)
        self.canvas_btn.setChecked(not fan)
        self.qs.setValue("fan_view", "true" if fan else "false")
        self.request_render()

    # ================================================================ timeline + rendering
    def rebuild(self):
        self.tl = Timeline(self.clips, self.sources)
        self._audio_cache = None
        if self.tl.total and self.frame >= self.tl.total:
            self.frame = max(0, self.tl.total - 1)
        for i in range(len(self.clips)):
            self._update_item(i)
        self._update_timebar()
        self._update_len_label()
        d = self.device()
        n = self.tl.total
        self.sb_len.setText(f"Length {fmt_time(n / ff.FPS)} · {n} frames")
        self.sb_size.setText(f"≈ {exporter.estimate_bytes(n, d) / 1e6:.1f} MB .bin")
        self.total_label.setText(fmt_time(n / ff.FPS))
        self.export_btn.setEnabled(bool(self.clips))
        self._queue_smart()
        self.request_render()

    def _update_timebar(self):
        sel = self.current_index()
        blocks = [(s.start, s.length, s.clip.name or "clip", self._clip_color(s.clip), i == sel)
                  for i, s in enumerate(self.tl.segments)]
        self.timebar.set_data(blocks, self.tl.total)
        self.timebar.set_pos(self.frame)

    def request_render(self):
        if not self.render_timer.isActive():
            self.render_timer.start()

    def _render_now(self):
        dev = self.device()
        scrub = getattr(self, "_scrub_source_frame", None)
        self._scrub_source_frame = None
        if not self.clips:
            self.preview.overlay_text = ("Drop media or Ctrl+V")
            self.preview.set_image(None)
            self.time_label.setText("0:00.00")
            return
        self.preview.overlay_text = ""
        try:
            if scrub is not None:
                c, f = scrub
                from ..project import render_clip
                src = self.sources.get(c.source_path)
                size = canvas_size_for(dev) if self.fan_view else PREVIEW_PX
                canvas = render_clip(c, src, 0, f, size)
            else:
                size = canvas_size_for(dev) if self.fan_view else PREVIEW_PX
                canvas = self.tl.render(self.frame, size)
            if self.fan_view:
                leds = fan_leds(canvas, dev, self.settings)
                img = ff.leds_to_sim(leds, dev, PREVIEW_PX)
            else:
                img = canvas
                if self.settings.master_brightness != 100:
                    img = np.clip(img.astype(np.float32) * self.settings.master_brightness / 100, 0, 255).astype(np.uint8)
                if not dev.rotate:
                    s = img.shape[0]
                    h = s // 3
                    top = (s - h) // 2
                    img = img.copy()
                    img[:top] = 0
                    img[top + h:] = 0
            self.preview.set_image(numpy_to_qimage(img))
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            self.msg(f"Preview error: {e}")
        self.time_label.setText(fmt_time(self.frame / ff.FPS))
        self.timebar.set_pos(self.frame)

    def seek(self, f: int):
        self.frame = int(max(0, min(max(0, self.tl.total - 1), f)))
        if self.playing:
            self.play_start_frame = self.frame
            self.clock.restart()
            self._start_audio()
        segs = self.tl.segment_at(self.frame)
        if segs and not self.playing:
            i = self.tl.index_of(segs[-1].clip)
            if i != self.current_index() and i >= 0:
                self.list.blockSignals(True)
                self.list.setCurrentRow(i)
                self.list.blockSignals(False)
                self._load_inspector()
                self._update_timebar()
        self.request_render()

    def step(self, d: int):
        if self.playing:
            self.toggle_play()
        self.seek(self.frame + d)

    def prev_clip(self):
        starts = [s.start for s in self.tl.segments if s.start < self.frame - 2]
        self.seek(starts[-1] if starts else 0)

    def next_clip(self):
        starts = [s.start for s in self.tl.segments if s.start > self.frame]
        if starts:
            self.seek(starts[0])

    def toggle_play(self):
        if not self.tl.total:
            return
        self.playing = not self.playing
        self.play_btn.setText("⏸" if self.playing else "▶")
        if self.playing:
            if self.frame >= self.tl.total - 1:
                self.frame = 0
            self.play_start_frame = self.frame
            self.clock.start()
            self.play_timer.start()
            self._start_audio()
        else:
            self.play_timer.stop()
            self._stop_audio()
            self.seek(self.frame)

    def _tick(self):
        f = self.play_start_frame + int(self.clock.elapsed() * ff.FPS / 1000)
        if f >= self.tl.total:
            if self.loop_btn.isChecked():
                self.frame = 0
                self.play_start_frame = 0
                self.clock.restart()
                self._start_audio()
            else:
                self.frame = self.tl.total - 1
                self.toggle_play()
                return
        elif f == self.frame:
            return
        else:
            self.frame = f
        segs = self.tl.segment_at(self.frame)
        if segs:
            i = self.tl.index_of(segs[-1].clip)
            if i != self.current_index():
                self.list.blockSignals(True)
                self.list.setCurrentRow(i)
                self.list.blockSignals(False)
                self._load_inspector()
                self._update_timebar()
        self._render_now()

    # ---- preview audio
    def _toggle_preview_audio(self, on):
        self.preview_audio = on
        self.qs.setValue("preview_audio", "true" if on else "false")
        if self.playing:
            self._start_audio() if on else self._stop_audio()

    def _start_audio(self):
        self._stop_audio()
        if not self.preview_audio:
            return
        try:
            from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
            if self._audio_cache is None:
                a = self.tl.audio()
                self._audio_cache = a if a is not None else False
            if self._audio_cache is False:
                return
            data = self._audio_cache[self.frame * ff.AUDIO_BYTES_PER_FRAME:]
            if len(data) < 100:
                return
            fmt = QAudioFormat()
            fmt.setSampleRate(ff.AUDIO_RATE)
            fmt.setChannelCount(1)
            fmt.setSampleFormat(QAudioFormat.UInt8)
            dev = QMediaDevices.defaultAudioOutput()
            if dev.isNull():
                return
            self._audio_bytes = QByteArray(data.tobytes())
            self._audio_buf = QBuffer()
            self._audio_buf.setData(self._audio_bytes)
            self._audio_buf.open(QIODevice.ReadOnly)
            self._audio_sink = QAudioSink(dev, fmt)
            self._audio_sink.start(self._audio_buf)
        except Exception as e:  # noqa: BLE001
            self.msg(f"Preview sound unavailable: {e}")

    def _stop_audio(self):
        if self._audio_sink is not None:
            try:
                self._audio_sink.stop()
            except Exception:  # noqa: BLE001
                pass
            self._audio_sink = None
        if self._audio_buf is not None:
            self._audio_buf.close()
            self._audio_buf = None

    # ================================================================ export
    def export(self, kind: str, only_selected: bool = False, each: bool = False):
        if not self.clips:
            QMessageBox.information(self, APP_NAME, "Timeline empty.")
            return
        loading = [s for s in self.sources.values() if not s.ready and not s.error
                   and any(c.source_path == s.path for c in self.clips)]
        if loading:
            QMessageBox.information(self, APP_NAME, "Import in progress.")
            return
        if self.playing:
            self.toggle_play()
        tl = Timeline([Clip.from_dict(c.to_dict()) for c in self.clips], self.sources)
        settings = copy.deepcopy(self.settings)
        only = self.current_index() if only_selected else None
        card = self.current_sd()
        sd = (card, sdcard.best_folder(card.root, self.sd_files)) if card and kind == "bin" else None
        dlg = ExportDialog(self, tl, settings, self.project_name(), kind,
                           self.qs.value("last_export_dir", ""), only, sd_card=sd)
        dlg.limit.setChecked(self.pref_bool("pref_limit10", True))
        if each:
            dlg.mode_each.setChecked(True)
        dlg.exec()
        self.refresh_sd(force=True)
        if dlg.out_dir and not dlg.used_sd:
            self.qs.setValue("last_export_dir", dlg.out_dir)

    def show_fan_guide(self):
        FanGuideDialog(self, lambda parent: self.make_tests(parent)).exec()

    def make_tests(self, parent=None):
        d = make_test_files(parent or self, self.qs.value("last_export_dir", os.path.expanduser("~")))
        if d:
            QMessageBox.information(parent or self, APP_NAME,
                                    f"Wrote {len(ff.DEVICES)} test patterns to:\n{d}")
            os.startfile(d)

    # ================================================================ projects
    def maybe_save(self) -> bool:
        if not self.dirty or not self.clips:
            return True
        r = QMessageBox.question(self, APP_NAME, "Save changes to this project?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Save:
            return self.save_project()
        return r == QMessageBox.Discard

    def new_project(self):
        if not self.maybe_save():
            return
        self.clips = []
        self._prune_sources()
        self.project_path = None
        self.frame = 0
        self._refresh_list()
        self.rebuild()
        self.undo_stack.clear()
        self._push_undo(initial=True)
        self.dirty = False
        self._update_title()

    def save_project(self, as_new=False) -> bool:
        path = self.project_path
        if as_new or not path:
            start = os.path.join(self.qs.value("last_project_dir", media.data_dir("projects")),
                                 self.project_name() + ".hfp")
            path, _ = QFileDialog.getSaveFileName(self, "Save project", start, PROJECT_FILTER)
            if not path:
                return False
        data = {"app": APP_NAME, "version": 1, "settings": self.settings.__dict__,
                "clips": [c.to_dict() for c in self.clips]}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        self.project_path = path
        self.qs.setValue("last_project_dir", os.path.dirname(path))
        self._add_recent(path)
        self.dirty = False
        self._update_title()
        self._clear_autosave()
        self.msg(f"Saved {os.path.basename(path)}")
        return True

    def open_project(self, path: str | None = None):
        if not path:
            if not self.maybe_save():
                return
            path, _ = QFileDialog.getOpenFileName(self, "Open project",
                                                  self.qs.value("last_project_dir", media.data_dir("projects")),
                                                  PROJECT_FILTER)
            if not path:
                return
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, APP_NAME, f"Couldn't open project:\n{e}")
            return
        self.clips = [Clip.from_dict(c) for c in data.get("clips", [])]
        for k, v in data.get("settings", {}).items():
            if hasattr(self.settings, k):
                setattr(self.settings, k, v)
        missing = [c.source_path for c in self.clips if not os.path.exists(c.source_path)]
        self._prune_sources()
        self._ensure_sources()
        self.project_path = path if not data.get("autosave") else data.get("project_path")
        if not data.get("autosave"):
            self._add_recent(path)
        self.frame = 0
        self._load_fan_settings_ui()
        self._refresh_list(select=0)
        self.rebuild()
        self.undo_stack.clear()
        self._push_undo(initial=True)
        self.dirty = bool(data.get("autosave"))
        self._update_title()
        if missing:
            QMessageBox.warning(self, APP_NAME, "Missing media:\n" + "\n".join(missing[:10]))

    def about(self):
        QMessageBox.about(self, APP_NAME,
                          f"<h3>{APP_NAME} {__import__('holofan').__version__}</h3><p>POV LED fan .bin encoder/editor. Bit-exact with 5D Displayer for all 11 device types.</p><p>{media.app_dir()}</p>")

    # ---- recent projects
    def _recent(self) -> list:
        v = self.qs.value("recent", [])
        if isinstance(v, str):
            v = [v] if v else []
        return [p for p in (v or []) if os.path.exists(p)]

    def _add_recent(self, path: str):
        lst = [p for p in self._recent() if os.path.normcase(p) != os.path.normcase(path)]
        self.qs.setValue("recent", [path] + lst[:9])

    def _fill_recent(self):
        self.recent_menu.clear()
        items = self._recent()
        if not items:
            a = self.recent_menu.addAction("(no recent projects)")
            a.setEnabled(False)
            return
        for p in items:
            self.recent_menu.addAction(os.path.basename(p), lambda p=p: self.maybe_save() and self.open_project(p))

    # ---- autosave / crash recovery
    def _autosave_path(self) -> str:
        return os.path.join(media.app_dir(), "autosave.hfp")

    def _autosave(self):
        if not self.dirty or not self.clips or not self.pref_bool("pref_autosave", True):
            return
        try:
            data = {"app": APP_NAME, "version": 1, "autosave": True, "project_path": self.project_path,
                    "settings": self.settings.__dict__, "clips": [c.to_dict() for c in self.clips]}
            tmp = self._autosave_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, self._autosave_path())
        except OSError:
            pass

    def _clear_autosave(self):
        try:
            os.remove(self._autosave_path())
        except OSError:
            pass

    def _offer_recovery(self):
        path = self._autosave_path()
        if not os.path.exists(path) or self.clips:
            return
        try:
            with open(path, encoding="utf-8") as f:
                n = len(json.load(f).get("clips", []))
        except (OSError, ValueError):
            self._clear_autosave()
            return
        r = QMessageBox.question(self, APP_NAME, f"Unclean shutdown detected. Restore autosave ({n} clips)?")
        if r == QMessageBox.Yes:
            self.open_project(path)
        else:
            self._clear_autosave()

    # ---- window layout memory
    def _restore_layout(self):
        g = self.qs.value("geometry")
        if g is not None:
            self.restoreGeometry(g)
        for key, sp in (("split_main", self.main_split), ("split_left", self.left_split)):
            st = self.qs.value(key)
            if st is not None:
                sp.restoreState(st)

    def _save_layout(self):
        self.qs.setValue("geometry", self.saveGeometry())
        self.qs.setValue("split_main", self.main_split.saveState())
        self.qs.setValue("split_left", self.left_split.saveState())

    # ---- extra windows
    def open_effects(self):
        if getattr(self, "_effects", None) is None:
            self._effects = EffectsDialog(self)
        self._effects.show()
        self._effects.raise_()
        self._effects.activateWindow()

    def quick_convert(self, paths=None):
        QuickConvertDialog(self, paths).exec()

    def closeEvent(self, e):
        if not self.maybe_save():
            e.ignore()
            return
        self._save_layout()
        self._clear_autosave()
        self._stop_audio()
        for s in self.sources.values():
            s.cancelled = True
        e.accept()
