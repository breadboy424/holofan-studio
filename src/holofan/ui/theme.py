ACCENT = "#22d3ee"      # cyan
ACCENT2 = "#a78bfa"     # violet
BG = "#0d0f14"
PANEL = "#151922"
PANEL2 = "#1b2030"
BORDER = "#262c3d"
TEXT = "#e6e9f2"
MUTED = "#8a93a8"
DANGER = "#f87171"

CLIP_COLORS = ["#22d3ee", "#a78bfa", "#f472b6", "#34d399", "#fbbf24", "#60a5fa", "#fb923c", "#e879f9"]

QSS = f"""
* {{ font-family: 'Segoe UI', 'Inter', sans-serif; font-size: 10pt; color: {TEXT}; }}
QMainWindow, QWidget#Root {{ background: {BG}; }}
QWidget {{ background: transparent; }}
QToolTip {{ background: {PANEL2}; color: {TEXT}; border: 1px solid {BORDER}; padding: 6px; border-radius: 6px; }}

QFrame#Panel {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 14px; }}
QFrame#Card {{ background: {PANEL2}; border: 1px solid {BORDER}; border-radius: 12px; }}
QFrame#TopBar {{ background: {PANEL}; border-bottom: 1px solid {BORDER}; }}
QLabel#Title {{ font-size: 15pt; font-weight: 700; letter-spacing: 0.5px; }}
QLabel#Subtle {{ color: {MUTED}; }}
QLabel#CardTitle {{ font-weight: 700; font-size: 9pt; color: {MUTED}; letter-spacing: 1.2px; }}
QLabel#Big {{ font-size: 12pt; font-weight: 600; }}
QLabel#Time {{ font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 11pt; color: {TEXT}; }}
QLabel#Badge {{ background: {PANEL2}; border: 1px solid {BORDER}; border-radius: 9px; padding: 2px 10px; color: {MUTED}; }}

QPushButton {{
    background: {PANEL2}; border: 1px solid {BORDER}; border-radius: 9px; padding: 7px 14px; font-weight: 600;
}}
QPushButton:hover {{ background: #232a3d; border-color: #343c54; }}
QPushButton:pressed {{ background: #11151f; }}
QPushButton:disabled {{ color: #555d70; }}
QPushButton:checked {{ background: #12313a; border-color: {ACCENT}; color: {ACCENT}; }}
QPushButton#Primary {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #06b6d4, stop:1 #8b5cf6);
    border: none; color: white; padding: 8px 18px;
}}
QPushButton#Primary:hover {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #22d3ee, stop:1 #a78bfa); }}
QPushButton#Primary:disabled {{ background: #2a3040; color: #6b7280; }}
QPushButton#Round {{ border-radius: 21px; min-width: 42px; max-width: 42px; min-height: 42px; max-height: 42px; padding: 0; font-size: 13pt; }}
QPushButton#PlayBtn {{
    border-radius: 26px; min-width: 52px; max-width: 52px; min-height: 52px; max-height: 52px; padding: 0;
    font-size: 16pt; color: white; border: none;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #06b6d4, stop:1 #8b5cf6);
}}
QPushButton#Flat {{ background: transparent; border: none; padding: 4px 8px; color: {MUTED}; }}
QPushButton#Flat:hover {{ color: {TEXT}; background: {PANEL2}; }}
QPushButton#Seg {{ border-radius: 0; padding: 6px 12px; }}
QPushButton#SegL {{ border-top-right-radius: 0; border-bottom-right-radius: 0; padding: 6px 12px; }}
QPushButton#SegR {{ border-top-left-radius: 0; border-bottom-left-radius: 0; padding: 6px 12px; }}

QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {{
    background: #10141d; border: 1px solid {BORDER}; border-radius: 8px; padding: 5px 8px; selection-background-color: {ACCENT};
}}
QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {{ border-color: #3a4360; }}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{ border-color: {ACCENT}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: {PANEL2}; border: 1px solid {BORDER}; selection-background-color: #1f3a44; outline: 0; padding: 4px; }}
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ width: 0; border: none; }}

QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px; border: 1px solid #3a4360; background: #10141d; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; image: url(__CHECK__); }}
QCheckBox::indicator:hover {{ border-color: {ACCENT}; }}
QRadioButton {{ spacing: 8px; }}
QRadioButton::indicator {{ width: 16px; height: 16px; border-radius: 9px; border: 1px solid #3a4360; background: #10141d; }}
QRadioButton::indicator:checked {{ border: 5px solid {ACCENT}; background: #0b0d12; width: 8px; height: 8px; }}
QRadioButton::indicator:hover {{ border-color: {ACCENT}; }}

QSlider::groove:horizontal {{ height: 4px; background: #2a3145; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #06b6d4, stop:1 #8b5cf6); border-radius: 2px; }}
QSlider::handle:horizontal {{ background: white; width: 14px; height: 14px; margin: -6px 0; border-radius: 7px; border: 2px solid {ACCENT}; }}
QSlider::handle:horizontal:hover {{ background: {ACCENT}; }}

QScrollArea {{ border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #2a3145; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #3a4360; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #2a3145; border-radius: 4px; min-width: 30px; }}

QListWidget {{ background: transparent; border: none; outline: 0; }}
QListWidget::item {{ border: none; }}

QProgressBar {{ background: #10141d; border: 1px solid {BORDER}; border-radius: 8px; height: 16px; text-align: center; font-size: 8pt; }}
QProgressBar::chunk {{ border-radius: 7px; background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #06b6d4, stop:1 #8b5cf6); }}

QMenuBar {{ background: {PANEL}; border-bottom: 1px solid {BORDER}; padding: 2px; }}
QMenuBar::item {{ padding: 5px 10px; border-radius: 6px; }}
QMenuBar::item:selected {{ background: {PANEL2}; }}
QMenu {{ background: {PANEL2}; border: 1px solid {BORDER}; border-radius: 10px; padding: 6px; }}
QMenu::item {{ padding: 6px 26px 6px 14px; border-radius: 6px; }}
QMenu::item:selected {{ background: #1f3a44; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 5px 8px; }}
QStatusBar {{ background: {PANEL}; border-top: 1px solid {BORDER}; color: {MUTED}; }}
QStatusBar QLabel {{ color: {MUTED}; padding: 0 8px; }}
QDialog {{ background: {BG}; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; padding: 7px 14px; color: {MUTED}; font-weight: 600; border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QTabBar::tab:hover {{ color: {TEXT}; }}
QMessageBox {{ background: {PANEL}; }}
QTextBrowser {{ background: {PANEL2}; border: 1px solid {BORDER}; border-radius: 10px; padding: 8px; }}
"""


def build_qss() -> str:
    """Stylesheet with a real checkmark image for checked boxes (drawn with Qt, saved as PNG)."""
    import os
    import tempfile
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPen
    d = os.path.join(tempfile.gettempdir(), "holofan_studio")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "check.png")
    img = QImage(18, 18, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor("#0b0d12"), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawPolyline([QPointF(4, 9.5), QPointF(7.5, 13), QPointF(14, 5.5)])
    p.end()
    img.save(path, "PNG")
    return QSS.replace("__CHECK__", path.replace("\\", "/"))
