import os
import sys
import traceback


def main():
    from PySide6.QtGui import QFont, QPalette, QColor
    from PySide6.QtWidgets import QApplication, QMessageBox

    from holofan.ui import theme
    from holofan.ui.main_window import MainWindow, app_icon

    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("HoloFanStudio.App")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("HoloFan Studio")
    app.setStyle("Fusion")
    pal = QPalette()
    for role, col in ((QPalette.Window, theme.BG), (QPalette.Base, "#10141d"), (QPalette.AlternateBase, theme.PANEL),
                      (QPalette.Text, theme.TEXT), (QPalette.WindowText, theme.TEXT), (QPalette.Button, theme.PANEL2),
                      (QPalette.ButtonText, theme.TEXT), (QPalette.Highlight, theme.ACCENT),
                      (QPalette.HighlightedText, "#0b0d12"), (QPalette.ToolTipBase, theme.PANEL2),
                      (QPalette.ToolTipText, theme.TEXT), (QPalette.PlaceholderText, theme.MUTED)):
        pal.setColor(role, QColor(col))
    app.setPalette(pal)
    app.setFont(QFont("Segoe UI", 10))
    app.setStyleSheet(theme.build_qss())
    app.setWindowIcon(app_icon())

    def excepthook(t, v, tb):
        txt = "".join(traceback.format_exception(t, v, tb))
        sys.stderr.write(txt)
        try:
            from holofan.media import app_dir
            with open(os.path.join(app_dir(), "error_log.txt"), "a", encoding="utf-8") as f:
                f.write(txt + "\n")
        except Exception:
            pass
        QMessageBox.critical(None, "HoloFan Studio", f"{v}\n\nTraceback written to error_log.txt")
    sys.excepthook = excepthook

    win = MainWindow()
    win.show()
    files = [a for a in sys.argv[1:] if os.path.exists(a)]
    if files:
        win.add_paths(files)
    if os.environ.get("HOLOFAN_SELFTEST"):
        _selftest(app, win, os.environ["HOLOFAN_SELFTEST"])
    sys.exit(app.exec())


def _selftest(app, win, out_dir):
    """Developer check: wait for imports, screenshot, export a .bin, write a report, quit."""
    import json
    import time
    from PySide6.QtCore import QTimer
    from holofan import exporter, fanformat as ff, media
    from holofan.project import Timeline
    t0 = time.time()

    def check():
        busy = [s for s in win.sources.values() if not s.ready and not s.error]
        if busy and time.time() - t0 < 60:
            QTimer.singleShot(300, check)
            return
        rep = {"ffmpeg": media.ffmpeg_exe(), "sources": {os.path.basename(p): [s.kind, s.ready, s.error, s.frame_count,
                                                                            s.audio is not None]
                                                      for p, s in win.sources.items()}}
        try:
            if os.environ.get("HOLOFAN_SELFTEST_SMART") and win.clips:
                from holofan import smartcut
                win.clips[0].smart_cut = True
                win.clips[0].smart_mode = os.environ["HOLOFAN_SELFTEST_SMART"]
                rep["models_available"] = [smartcut.available(m) for m in smartcut.MODES]
            win._render_now()
            win.grab().save(os.path.join(out_dir, "selftest.png"))
            path = os.path.join(out_dir, "selftest.bin")
            n = exporter.write_bin(Timeline(win.clips, win.sources), win.settings, path)
            rep["bin_frames"] = n
            if os.environ.get("HOLOFAN_SELFTEST_SMART") and win.clips:
                from holofan import smartcut
                c = win.clips[0]
                s = win.sources[c.source_path]
                rep["smart_progress"] = smartcut.progress_of(s, range(s.frame_count), c.smart_mode)
            rep["bin_read"] = list(map(str, ff.read_bin_info(path)[::2]))
        except Exception as e:
            rep["error"] = repr(e)
        with open(os.path.join(out_dir, "selftest.json"), "w") as f:
            json.dump(rep, f, indent=1)
        win.dirty = False
        app.quit()
    QTimer.singleShot(1500, check)


if __name__ == "__main__":
    main()
