"""Importing media (images, GIFs, videos, existing .bin files) into 20 fps frame stores."""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict

import numpy as np
from PIL import Image, ImageSequence

from . import fanformat as ff

FPS = ff.FPS
PROXY_MAX = 640          # longest side of stored frames
JPEG_Q = 90

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".jfif", ".ico"}
ANIM_EXT = {".gif", ".webp", ".apng"}
VIDEO_EXT = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".flv", ".wmv", ".m4v", ".mpg", ".mpeg",
             ".rm", ".rmvb", ".3gp", ".ts", ".mts", ".ogv"}
BIN_EXT = {".bin"}
ALL_EXT = IMAGE_EXT | ANIM_EXT | VIDEO_EXT | BIN_EXT

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def data_dir(sub: str) -> str:
    p = os.path.join(app_dir(), sub)
    os.makedirs(p, exist_ok=True)
    return p


_ffmpeg_path = None


def ffmpeg_exe() -> str:
    global _ffmpeg_path
    if _ffmpeg_path:
        return _ffmpeg_path
    cands = [
        os.path.join(app_dir(), "ffmpeg", "ffmpeg.exe"),
        os.path.join(getattr(sys, "_MEIPASS", app_dir()), "ffmpeg", "ffmpeg.exe"),
        os.path.join(app_dir(), "ffmpeg.exe"),
    ]
    if os.environ.get("FFMPEG"):
        cands.insert(0, os.environ["FFMPEG"])
    for c in cands:
        if os.path.isfile(c):
            _ffmpeg_path = c
            return c
    w = shutil.which("ffmpeg")
    if w:
        _ffmpeg_path = w
        return w
    raise RuntimeError("ffmpeg.exe was not found. Put it in the 'ffmpeg' folder next to the app.")


_encoders: set | None = None


def has_encoder(name: str) -> bool:
    """Whether the bundled ffmpeg build provides an encoder (the release ships an LGPL build without x264)."""
    global _encoders
    if _encoders is None:
        try:
            p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-encoders"], capture_output=True,
                               creationflags=NO_WINDOW, timeout=30)
            _encoders = {ln.split()[1] for ln in p.stdout.decode("utf-8", "replace").splitlines()
                         if len(ln.split()) > 1 and len(ln.split()[0]) == 6}
        except Exception:  # noqa: BLE001
            _encoders = set()
    return name in _encoders


def h264_args() -> list[str]:
    """Best available H.264 encoder: x264 (GPL builds) > OpenH264 > Media Foundation > MPEG-4 part 2."""
    if has_encoder("libx264"):
        return ["-c:v", "libx264", "-crf", "18", "-preset", "medium"]
    if has_encoder("libopenh264"):
        return ["-c:v", "libopenh264", "-b:v", "8M", "-allow_skip_frames", "0"]
    if has_encoder("h264_mf"):
        return ["-c:v", "h264_mf", "-b:v", "8M"]
    return ["-c:v", "mpeg4", "-q:v", "2"]


def kind_for_path(path: str) -> str | None:
    ext = os.path.splitext(path)[1].lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in ANIM_EXT:
        return "anim"
    if ext in VIDEO_EXT:
        return "video"
    if ext in BIN_EXT:
        return "bin"
    return None


def _fit_proxy(img: Image.Image) -> Image.Image:
    w, h = img.size
    m = max(w, h)
    if m > PROXY_MAX:
        s = PROXY_MAX / m
        img = img.resize((max(1, round(w * s)), max(1, round(h * s))), Image.LANCZOS)
    return img


def _flatten_black(img: Image.Image) -> Image.Image:
    """Composite anything with transparency onto plain black (#000000)."""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
        bg.alpha_composite(rgba)
        return bg.convert("RGB")
    return img.convert("RGB")


def _to_jpeg(img: Image.Image) -> bytes:
    b = io.BytesIO()
    img.save(b, "JPEG", quality=JPEG_Q, subsampling=0)
    return b.getvalue()


class MediaSource:
    """Decoded media stored as JPEG frames at 20 fps (plus optional 32 kHz u8 audio)."""

    def __init__(self, path: str, kind: str):
        self.path = path
        self.kind = kind                    # image | anim | video | bin
        self.name = os.path.splitext(os.path.basename(path))[0]
        self.frames: list[bytes] = []
        self.audio: np.ndarray | None = None
        self.size = (0, 0)
        self.ready = False
        self.error: str | None = None
        self.progress = 0.0
        self.has_alpha = False
        self.native_fps: float | None = None
        self._cache: OrderedDict[int, Image.Image] = OrderedDict()
        self._lock = threading.Lock()
        self.thumb: Image.Image | None = None
        self.cancelled = False
        self.bg_suggest: str | None = None     # "#rrggbb" if the media has a solid, non-black background

    # ---------------------------------------------------------------- access
    @property
    def frame_count(self) -> int:
        return len(self.frames)

    @property
    def duration(self) -> float:
        return self.frame_count / FPS

    @property
    def is_still(self) -> bool:
        return self.kind == "image"

    def get_frame(self, i: int) -> Image.Image:
        n = len(self.frames)
        if n == 0:
            return Image.new("RGB", (16, 16), (0, 0, 0))
        i = max(0, min(n - 1, int(i)))
        with self._lock:
            img = self._cache.get(i)
            if img is not None:
                self._cache.move_to_end(i)
                return img
        img = Image.open(io.BytesIO(self.frames[i]))
        img.load()
        img = img.convert("RGB")
        with self._lock:
            self._cache[i] = img
            while len(self._cache) > 48:
                self._cache.popitem(last=False)
        return img

    def _make_thumb(self):
        if self.frames:
            im = self.get_frame(min(len(self.frames) - 1, len(self.frames) // 3)).copy()
            im.thumbnail((128, 128), Image.LANCZOS)
            self.thumb = im

    # ---------------------------------------------------------------- loading
    def load(self, progress_cb=None):
        try:
            if self.kind == "image":
                self._load_image()
            elif self.kind == "anim":
                self._load_anim(progress_cb)
            elif self.kind == "video":
                self._load_video(progress_cb)
            elif self.kind == "bin":
                self._load_bin(progress_cb)
            else:
                raise ValueError("Unsupported file type")
            if not self.frames:
                raise ValueError("No frames could be read from this file.")
            self._make_thumb()
            if self.kind != "bin":
                self.bg_suggest = detect_solid_background(self)
            self.ready = True
            self.progress = 1.0
        except Exception as e:  # noqa: BLE001
            self.error = str(e) or e.__class__.__name__
        if progress_cb:
            progress_cb(self)

    def _load_image(self):
        img = Image.open(self.path)
        try:
            from PIL import ImageOps
            img = ImageOps.exif_transpose(img)
        except Exception:  # noqa: BLE001
            pass
        self.has_alpha = img.mode in ("RGBA", "LA", "P")
        img = _fit_proxy(_flatten_black(img))
        self.size = img.size
        self.frames = [_to_jpeg(img)]

    def _load_anim(self, progress_cb):
        img = Image.open(self.path)
        n = getattr(img, "n_frames", 1)
        if n <= 1:
            self.kind = "image"
            self._load_image()
            return
        src, durs = [], []
        for k, fr in enumerate(ImageSequence.Iterator(img)):
            if self.cancelled:
                raise RuntimeError("Cancelled")
            d = fr.info.get("duration", 100) or 100
            if d < 20:            # browsers treat tiny GIF delays as 100 ms
                d = 100
            rgba = fr.convert("RGBA")
            self.has_alpha = self.has_alpha or rgba.getextrema()[3][0] < 255
            flat = _fit_proxy(_flatten_black(rgba))     # GIF background -> plain black #000000
            src.append(_to_jpeg(flat))
            durs.append(d)
            self.progress = 0.8 * (k + 1) / n
            if progress_cb and k % 5 == 0:
                progress_cb(self)
        self.size = Image.open(io.BytesIO(src[0])).size
        total = sum(durs)
        self.native_fps = 1000.0 * len(durs) / total
        out_n = max(1, round(total / (1000 / FPS)))
        ends = np.cumsum(durs)
        frames = []
        for k in range(out_n):
            t = k * 1000 / FPS
            idx = int(np.searchsorted(ends, t, side="right"))
            frames.append(src[min(idx, len(src) - 1)])
        self.frames = frames

    def _probe(self):
        try:
            p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", self.path], capture_output=True,
                               creationflags=NO_WINDOW, timeout=60)
            txt = p.stderr.decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return None, False, None
        dur = None
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", txt)
        if m:
            dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        fps = None
        m = re.search(r"Video:.*?(\d+(?:\.\d+)?) fps", txt)
        if m:
            fps = float(m.group(1))
        return dur, ("Audio:" in txt), fps

    def _load_video(self, progress_cb):
        dur, has_audio, fps = self._probe()
        self.native_fps = fps
        scale = (f"scale='if(gt(iw,ih),min({PROXY_MAX},iw),-2)':'if(gt(iw,ih),-2,min({PROXY_MAX},ih))'"
                 ":flags=lanczos")
        cmd = [ffmpeg_exe(), "-v", "error", "-i", self.path, "-an", "-sn",
               "-vf", f"fps={FPS},{scale},format=yuvj444p", "-f", "image2pipe", "-c:v", "mjpeg",
               "-q:v", "3", "-"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
        expected = (dur or 0) * FPS
        buf = bytearray()
        frames = []
        last = time.time()
        try:
            while True:
                if self.cancelled:
                    proc.kill()
                    raise RuntimeError("Cancelled")
                chunk = proc.stdout.read(1 << 16)
                if not chunk:
                    break
                buf += chunk
                while True:
                    s = buf.find(b"\xff\xd8")
                    if s < 0:
                        break
                    e = buf.find(b"\xff\xd9", s + 2)
                    if e < 0:
                        break
                    frames.append(bytes(buf[s:e + 2]))
                    del buf[:e + 2]
                if expected and time.time() - last > 0.15:
                    self.progress = min(0.95, len(frames) / expected) * (0.9 if has_audio else 1.0)
                    last = time.time()
                    if progress_cb:
                        progress_cb(self)
        finally:
            proc.wait()
        if not frames:
            err = proc.stderr.read().decode("utf-8", "replace").strip()
            raise RuntimeError(err.splitlines()[-1] if err else "Could not decode video")
        self.frames = frames
        self.size = Image.open(io.BytesIO(frames[0])).size
        if has_audio:
            self.audio = extract_audio(self.path)

    def _load_bin(self, progress_cb):
        dev, hlen, n = ff.read_bin_info(self.path)
        self.bin_device = dev
        size = 480
        frames, audio = [], []
        any_audio = False
        for k, (leds, aud) in enumerate(ff.read_bin_frames(self.path)):
            if self.cancelled:
                raise RuntimeError("Cancelled")
            lin = ff.INV_GAMMA_TAB[leds]
            canvas = ff.leds_to_canvas(lin, dev, size)
            frames.append(_to_jpeg(Image.fromarray(canvas)))
            audio.append(np.frombuffer(aud, np.uint8))
            any_audio = any_audio or bool(np.any(audio[-1]))
            self.progress = (k + 1) / n
            if progress_cb and k % 10 == 0:
                progress_cb(self)
        self.frames = frames
        self.size = (size, size)
        if any_audio:
            self.audio = np.concatenate(audio)


def detect_solid_background(src: "MediaSource") -> str | None:
    """If the picture's edges are one flat, non-black colour (e.g. a white GIF background), return it as #rrggbb.
    On a hologram fan such a background lights up the whole disc, so it's worth switching off."""
    n = src.frame_count
    if n == 0:
        return None
    picks = sorted({0, n // 2, max(0, n - 1)})
    meds = []
    for k in picks:
        a = np.asarray(src.get_frame(k)).astype(np.int16)
        h, w = a.shape[:2]
        if h < 8 or w < 8:
            return None
        b = max(1, min(h, w) // 60)
        border = np.concatenate([a[:b].reshape(-1, 3), a[-b:].reshape(-1, 3),
                                 a[:, :b].reshape(-1, 3), a[:, -b:].reshape(-1, 3)])
        med = np.median(border, axis=0)
        close = (np.abs(border - med).max(axis=1) <= 28).mean()
        if close < 0.88:
            return None
        # the "background" must leave something behind: a picture that is one flat colour is the subject itself
        whole = (np.abs(a.reshape(-1, 3) - med).max(axis=1) <= 28).mean()
        if whole > 0.92:
            return None
        meds.append(med)
    meds = np.array(meds)
    if np.abs(meds - meds[0]).max() > 24:      # background changes over time -> not a solid colour
        return None
    med = meds.mean(axis=0)
    if med.max() < 45:                          # already (near) black: nothing to do
        return None
    r, g, b = (int(round(x)) for x in med)
    return f"#{r:02x}{g:02x}{b:02x}"


def extract_audio(path: str) -> np.ndarray | None:
    cmd = [ffmpeg_exe(), "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(ff.AUDIO_RATE),
           "-f", "u8", "-"]
    try:
        p = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW, timeout=1800)
    except Exception:  # noqa: BLE001
        return None
    if p.returncode != 0 or not p.stdout:
        return None
    return np.frombuffer(p.stdout, dtype=np.uint8).copy()


# ---------------------------------------------------------------- pasted / downloaded media
def save_pasted_image(qimage) -> str:
    folder = data_dir("media")
    path = os.path.join(folder, time.strftime("pasted_%Y%m%d_%H%M%S") + ".png")
    qimage.save(path, "PNG")
    return path


def save_pasted_bytes(data: bytes, ext: str) -> str:
    folder = data_dir("media")
    path = os.path.join(folder, time.strftime("pasted_%Y%m%d_%H%M%S") + ext)
    with open(path, "wb") as f:
        f.write(data)
    return path


_EXT_BY_CTYPE = {
    "image/gif": ".gif", "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
    "image/bmp": ".bmp", "video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov",
}


def download_url(url: str) -> str:
    """Download a GIF / image / video link into the media folder and return the local path."""
    url = url.strip()
    # common GIF sites: turn page links into the media file where it is easy to do so
    m = re.match(r"https?://(?:www\.)?giphy\.com/(?:gifs|stickers)/(?:.*-)?([A-Za-z0-9]+)/?$", url)
    if m:
        url = f"https://media.giphy.com/media/{m.group(1)}/giphy.gif"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 HoloFanStudio"})
    with urllib.request.urlopen(req, timeout=60) as r:
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        data = r.read(400 * 1024 * 1024)
    if ctype.startswith("text/html"):
        # try to find a direct media link (og:video / og:image) in the page
        html = data.decode("utf-8", "replace")
        for prop in ("og:video", "og:video:url", "og:image"):
            mm = re.search(r'<meta[^>]+property=["\']%s["\'][^>]+content=["\']([^"\']+)' % re.escape(prop), html)
            if mm:
                return download_url(mm.group(1))
        raise RuntimeError("That link is a web page, not a GIF/image/video file.")
    ext = _EXT_BY_CTYPE.get(ctype)
    if not ext:
        ext = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower() or ".bin"
    name = os.path.splitext(os.path.basename(urllib.parse.urlparse(url).path))[0] or "download"
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", name)[:40] or "download"
    folder = data_dir("media")
    path = os.path.join(folder, f"{name}_{time.strftime('%H%M%S')}{ext}")
    with open(path, "wb") as f:
        f.write(data)
    return path
