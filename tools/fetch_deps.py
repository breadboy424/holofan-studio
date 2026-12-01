"""Download the binary dependencies that are not stored in git:

    ffmpeg/ffmpeg.exe   LGPL build of FFmpeg (BtbN/FFmpeg-Builds, win64-lgpl)
    models/*.onnx       U^2-Net segmentation models (Apache-2.0), ONNX exports published by rembg

Usage:  python tools/fetch_deps.py
"""
import io
import os
import shutil
import sys
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FFMPEG_URL = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-lgpl.zip"
MODELS = {
    "u2net_human_seg.onnx": "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net_human_seg.onnx",
    "u2netp.onnx": "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx",
}


def fetch(url: str) -> bytes:
    print("GET", url)
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "holofan-build"})) as r:
        return r.read()


def main():
    ff_dir = os.path.join(ROOT, "ffmpeg")
    if not os.path.isfile(os.path.join(ff_dir, "ffmpeg.exe")):
        os.makedirs(ff_dir, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(fetch(FFMPEG_URL))) as z:
            for n in z.namelist():
                base = os.path.basename(n)
                if base in ("ffmpeg.exe", "LICENSE.txt"):
                    with z.open(n) as src, open(os.path.join(ff_dir, base), "wb") as dst:
                        shutil.copyfileobj(src, dst)
    m_dir = os.path.join(ROOT, "models")
    os.makedirs(m_dir, exist_ok=True)
    for name, url in MODELS.items():
        path = os.path.join(m_dir, name)
        if not os.path.isfile(path):
            data = fetch(url)
            with open(path, "wb") as f:
                f.write(data)
    print("ok")


if __name__ == "__main__":
    sys.exit(main())
