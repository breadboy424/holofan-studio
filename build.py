"""Build the portable Windows release.

    pip install -r requirements.txt
    python tools/fetch_deps.py            # LGPL ffmpeg + AI models (not stored in git)
    python build.py [output folder]       # default: dist/

Env overrides: FFMPEG (path to ffmpeg.exe), HOLOFAN_MODELS (models folder), HOLOFAN_BUILD_DIR (temp build dir).
"""
import math
import os
import shutil
import subprocess
import sys

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "src")
BUILD = os.environ.get("HOLOFAN_BUILD_DIR", os.path.join(HERE, "_build"))
NAME = "HoloFan Studio"


def make_icon(path):
    S = 256
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse([8, 8, S - 8, S - 8], fill=(13, 15, 20, 255))
    cols = [(34, 211, 238), (139, 92, 246), (244, 114, 182), (251, 191, 36), (52, 211, 153), (34, 211, 238)]
    for a in range(360):
        t = a / 360 * 5
        i = int(t)
        f = t - i
        c = tuple(int(cols[i][k] * (1 - f) + cols[min(i + 1, 5)][k] * f) for k in range(3))
        d.arc([34, 34, S - 34, S - 34], a - 90, a - 88, fill=c + (255,), width=26)
    cx = cy = S / 2
    for ang in (90, 330, 210):
        r = math.radians(ang)
        d.line([cx, cy, cx + 66 * math.cos(r), cy - 66 * math.sin(r)], fill="white", width=14)
    d.ellipse([cx - 14, cy - 14, cx + 14, cy + 14], fill="white")
    im.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def main():
    out_root = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "dist")
    ffmpeg = os.environ.get("FFMPEG") or os.path.join(HERE, "ffmpeg", "ffmpeg.exe")
    models = os.environ.get("HOLOFAN_MODELS") or os.path.join(HERE, "models")
    for p in (ffmpeg, os.path.join(models, "u2net_human_seg.onnx"), os.path.join(models, "u2netp.onnx")):
        if not os.path.isfile(p):
            sys.exit(f"missing {p} — run: python tools/fetch_deps.py")
    os.makedirs(BUILD, exist_ok=True)
    ico = os.path.join(BUILD, "icon.ico")
    make_icon(ico)
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--onedir",
           "--name", NAME, "--icon", ico, "--paths", SRC,
           "--distpath", os.path.join(BUILD, "dist"), "--workpath", os.path.join(BUILD, "work"),
           "--specpath", BUILD,
           "--exclude-module", "tkinter", "--exclude-module", "matplotlib",
           "--exclude-module", "PySide6.QtWebEngineCore", "--exclude-module", "PySide6.QtQml",
           "--exclude-module", "PySide6.QtQuick", "--exclude-module", "PySide6.Qt3DCore",
           "--exclude-module", "PySide6.QtPdf", "--exclude-module", "PySide6.QtCharts",
           "--hidden-import", "PySide6.QtMultimedia",
           "--hidden-import", "onnxruntime", "--collect-binaries", "onnxruntime",
           os.path.join(SRC, "holofan_main.py")]
    print(" ".join(cmd))
    subprocess.check_call(cmd)
    built = os.path.join(BUILD, "dist", NAME)
    # binary dependencies next to the exe
    os.makedirs(os.path.join(built, "ffmpeg"), exist_ok=True)
    shutil.copy2(ffmpeg, os.path.join(built, "ffmpeg", "ffmpeg.exe"))
    os.makedirs(os.path.join(built, "models"), exist_ok=True)
    for m in ("u2net_human_seg.onnx", "u2netp.onnx"):
        shutil.copy2(os.path.join(models, m), os.path.join(built, "models", m))
    # licenses and docs
    if os.path.isdir(os.path.join(built, "licenses")):
        shutil.rmtree(os.path.join(built, "licenses"))
    shutil.copytree(os.path.join(HERE, "licenses"), os.path.join(built, "licenses"))
    shutil.copy2(os.path.join(HERE, "LICENSE"), os.path.join(built, "LICENSE.txt"))
    shutil.copy2(os.path.join(HERE, "THIRD_PARTY_NOTICES.md"), os.path.join(built, "THIRD_PARTY_NOTICES.md"))
    shutil.copy2(os.path.join(HERE, "docs", "README.txt"), os.path.join(built, "README.txt"))
    # copy to destination (an existing install keeps its settings / media / cache)
    dest = os.path.join(out_root, NAME)
    os.makedirs(dest, exist_ok=True)
    for item in os.listdir(built):
        s, t = os.path.join(built, item), os.path.join(dest, item)
        if os.path.isdir(s):
            shutil.copytree(s, t, dirs_exist_ok=True)     # OneDrive marks folders read-only: copy over, don't delete
        else:
            shutil.copy2(s, t)
    print("Built into", dest)


if __name__ == "__main__":
    main()
