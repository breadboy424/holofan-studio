"""Writing .bin files (5D Displayer format), MP4 files and fan test patterns."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import fanformat as ff
from .media import NO_WINDOW, ffmpeg_exe, h264_args
from .project import ProjectSettings, Timeline, canvas_size_for, fan_leds


class Cancelled(Exception):
    pass


def safe_name(name: str, limit10: bool) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" .") or "video"
    if limit10:
        b = name.encode("utf-8")[:10]
        name = b.decode("utf-8", "ignore").strip(" .") or "video"
    return name


def estimate_bytes(frames: int, dev: ff.Device) -> int:
    return 300 + frames * dev.frame_bytes + ff.TRAILER_BYTES


def is_single_still(tl: Timeline) -> bool:
    if len(tl.segments) != 1:
        return False
    c = tl.segments[0].clip
    s = tl.segments[0].src
    return bool(s and s.is_still and not c.spin and not c.fade_in and not c.fade_out)


def prepare_smart(tl: Timeline, on_stage=None, cancel=lambda: False):
    """Make sure every frame that uses the AI cut-out has been analysed before rendering."""
    jobs = tl.smart_jobs()
    if not jobs:
        return
    from . import smartcut
    total = sum(len(smartcut.missing(s, idx, m)) for s, idx, m in jobs)
    done = 0
    for src, idx, mode in jobs:
        base = done

        def prog(n, t, base=base):
            if on_stage:
                on_stage("Smart cut-out (AI)", base + n, max(1, total))
        smartcut.compute(src, idx, mode, progress=prog, cancel=cancel)
        done = base + len(idx)
        if cancel():
            raise Cancelled()


def write_bin(tl: Timeline, settings: ProjectSettings, path: str, progress=None, cancel=lambda: False,
              frame_range: tuple[int, int] | None = None, on_stage=None) -> int:
    """Write a .bin for the timeline (or a frame range of it). Returns the frame count."""
    prepare_smart(tl, on_stage, cancel)
    dev = ff.DEVICE_BY_NAME.get(settings.device, ff.DEFAULT_DEVICE)
    size = canvas_size_for(dev)
    a, b = frame_range or (0, tl.total)
    if frame_range is None and is_single_still(tl):
        b = a + 1                      # like 5D Displayer: a still picture is one frame
    n = max(0, b - a)
    audio = tl.audio()
    if audio is not None:
        audio = audio[a * ff.AUDIO_BYTES_PER_FRAME:b * ff.AUDIO_BYTES_PER_FRAME]
    silent = bytes(ff.AUDIO_BYTES_PER_FRAME)
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(ff.make_header(dev))
        for i in range(n):
            if cancel():
                f.close()
                os.remove(tmp)
                raise Cancelled()
            canvas = tl.render(a + i, size)
            leds = fan_leds(canvas, dev, settings)
            f.write(ff.leds_to_bin(leds, dev, gamma=settings.gamma))
            if audio is not None:
                chunk = audio[i * ff.AUDIO_BYTES_PER_FRAME:(i + 1) * ff.AUDIO_BYTES_PER_FRAME].tobytes()
                f.write(chunk.ljust(ff.AUDIO_BYTES_PER_FRAME, b"\x80"))
            else:
                f.write(silent)
            if progress and (i % 4 == 0 or i == n - 1):
                progress(i + 1, n)
        f.write(bytes(ff.TRAILER_BYTES))
    os.replace(tmp, path)
    return n


def write_mp4(tl: Timeline, settings: ProjectSettings, path: str, fan_look: bool, progress=None,
              cancel=lambda: False, size: int = 720, on_stage=None) -> int:
    prepare_smart(tl, on_stage, cancel)
    dev = ff.DEVICE_BY_NAME.get(settings.device, ff.DEFAULT_DEVICE)
    n = tl.total
    audio = tl.audio()
    afile = None
    cmd = [ffmpeg_exe(), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size}x{size}",
           "-r", str(ff.FPS), "-i", "-"]
    if audio is not None:
        fd, afile = tempfile.mkstemp(suffix=".u8")
        with os.fdopen(fd, "wb") as fa:
            fa.write(audio.tobytes())
        cmd += ["-f", "u8", "-ar", str(ff.AUDIO_RATE), "-ac", "1", "-i", afile, "-c:a", "aac", "-b:a", "128k"]
    cmd += h264_args() + ["-pix_fmt", "yuv420p", "-movflags", "+faststart", "-shortest", path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    csize = canvas_size_for(dev)
    try:
        for i in range(n):
            if cancel():
                proc.kill()
                raise Cancelled()
            if fan_look:
                canvas = tl.render(i, csize)
                leds = fan_leds(canvas, dev, settings)
                frame = ff.leds_to_sim(leds, dev, size)
            else:
                frame = tl.render(i, size)
            proc.stdin.write(np.ascontiguousarray(frame).tobytes())
            if progress and (i % 4 == 0 or i == n - 1):
                progress(i + 1, n)
        proc.stdin.close()
        proc.wait()
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.read().decode("utf-8", "replace")[-500:])
    finally:
        if afile and os.path.exists(afile):
            os.remove(afile)
    return n


# ---------------------------------------------------------------- test patterns
def _font(px: int):
    for name in ("segoeuib.ttf", "arialbd.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, px)
        except OSError:
            continue
    return ImageFont.load_default()


def test_pattern_canvas(dev: ff.Device, size: int, t: float) -> np.ndarray:
    img = Image.new("RGB", (size, size), (0, 0, 0))
    d = ImageDraw.Draw(img)
    c = size / 2
    if dev.rotate:
        r = size / 2 - 3
        cols = [(255, 0, 0), (255, 140, 0), (255, 255, 0), (0, 255, 0), (0, 160, 255), (160, 0, 255)]
        for k, col in enumerate(cols):
            a0 = k * 60 + t * 90
            d.pieslice([c - r, c - r, c + r, c + r], a0, a0 + 60, fill=col)
        d.ellipse([c - r * 0.72, c - r * 0.72, c + r * 0.72, c + r * 0.72], fill=(0, 0, 0))
        d.ellipse([c - r * 0.70, c - r * 0.70, c + r * 0.70, c + r * 0.70], outline=(255, 255, 255), width=max(2, size // 90))
    else:
        h = size // 3
        top = (size - h) // 2
        for k in range(6):
            col = [(255, 0, 0), (255, 140, 0), (255, 255, 0), (0, 255, 0), (0, 160, 255), (160, 0, 255)][k]
            x0 = int((k / 6 + t * 0.25) % 1 * size)
            d.rectangle([x0, top, x0 + size // 6, top + h // 5], fill=col)
    label = dev.name.replace("F-", "")
    f = _font(int(size * (0.2 if len(label) <= 6 else 0.15)))
    bb = d.textbbox((0, 0), label, font=f)
    d.text((c - (bb[2] - bb[0]) / 2 - bb[0], c - (bb[3] - bb[1]) / 2 - bb[1]), label, font=f, fill=(255, 255, 255))
    f2 = _font(int(size * 0.07))
    sub = f"{dev.cols} LEDs"
    bb = d.textbbox((0, 0), sub, font=f2)
    d.text((c - (bb[2] - bb[0]) / 2 - bb[0], c + size * 0.14), sub, font=f2, fill=(0, 220, 255))
    return np.asarray(img)


def write_test_pattern(dev: ff.Device, path: str, seconds: float = 6.0):
    size = canvas_size_for(dev)
    n = int(seconds * ff.FPS)
    settings = ProjectSettings(device=dev.name, smooth=True, gamma=True)
    with open(path, "wb") as f:
        f.write(ff.make_header(dev))
        for i in range(n):
            canvas = test_pattern_canvas(dev, size, i / ff.FPS)
            f.write(ff.leds_to_bin(fan_leds(canvas, dev, settings), dev))
            f.write(bytes(ff.AUDIO_BYTES_PER_FRAME))
        f.write(bytes(ff.TRAILER_BYTES))
