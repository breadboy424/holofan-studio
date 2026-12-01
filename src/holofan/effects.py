"""Original hologram animations generated in the app (all loop seamlessly, black background = LEDs off).

Each effect is   f(p, size, color, text) -> PIL RGB image,  where p in [0, 1) is the position in the loop
and color is an (r, g, b) tuple or None for rainbow colours.
"""
from __future__ import annotations

import colorsys
import math
import os
import subprocess
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from . import fanformat as ff

TAU = math.tau


def _rainbow(x: float, sat: float = 1.0, val: float = 1.0):
    r, g, b = colorsys.hsv_to_rgb(x % 1.0, sat, val)
    return int(r * 255), int(g * 255), int(b * 255)


def _col(color, x: float):
    return color if color is not None else _rainbow(x)


def _glow(img: Image.Image, radius: float, strength: float = 1.0) -> Image.Image:
    """Neon glow: add blurred copies on top of the sharp image."""
    g1 = img.filter(ImageFilter.GaussianBlur(radius))
    g2 = img.filter(ImageFilter.GaussianBlur(radius * 3))
    a = np.asarray(img).astype(np.float32)
    a += np.asarray(g1).astype(np.float32) * 1.2 * strength + np.asarray(g2).astype(np.float32) * 0.8 * strength
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def _font(px: int):
    for name in ("segoeuib.ttf", "arialbd.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, px)
        except OSError:
            continue
    return ImageFont.load_default()


def _rot(points, ax, ay, az=0.0):
    x, y, z = points[:, 0], points[:, 1], points[:, 2]
    ca, sa = math.cos(ay), math.sin(ay)
    x, z = x * ca + z * sa, -x * sa + z * ca
    cb, sb = math.cos(ax), math.sin(ax)
    y, z = y * cb - z * sb, y * sb + z * cb
    cc, sc = math.cos(az), math.sin(az)
    x, y = x * cc - y * sc, x * sc + y * cc
    return np.stack([x, y, z], axis=1)


def _project(p, size, scale, dist=3.2):
    f = dist / (dist + p[:, 2])
    return np.stack([size / 2 + p[:, 0] * scale * f, size / 2 - p[:, 1] * scale * f], axis=1), f


# ---------------------------------------------------------------- effects
def globe(p, size, color, text):
    img = Image.new("RGB", (size, size))
    d = ImageDraw.Draw(img)
    ay = p * (TAU / 12)         # meridians every 30 deg: rotate exactly one spacing per loop -> seamless
    tilt = math.radians(18)
    R = size * 0.40
    w = max(2, size // 160)
    for lat in range(-60, 61, 30):
        th = np.linspace(0, TAU, 121)          # 3 deg steps: a 30 deg turn lands on the same points
        la = math.radians(lat)
        pts = np.stack([np.cos(th) * math.cos(la), np.full_like(th, math.sin(la)), np.sin(th) * math.cos(la)], 1)
        pr, f = _project(_rot(pts, tilt, ay), size, R)
        for i in range(len(pr) - 1):
            front = f[i] > 1.0
            c = _col(color, (lat + 90) / 180)
            c = c if front else tuple(int(v * 0.35) for v in c)
            d.line([tuple(pr[i]), tuple(pr[i + 1])], fill=c, width=w)
    for lon in range(0, 360, 30):
        ph = np.linspace(-math.pi / 2, math.pi / 2, 60)
        lo = math.radians(lon)
        pts = np.stack([np.cos(ph) * math.cos(lo), np.sin(ph), np.cos(ph) * math.sin(lo)], 1)
        pr, f = _project(_rot(pts, tilt, ay), size, R)
        for i in range(len(pr) - 1):
            front = f[i] > 1.0
            c = _col(color, (ph[i] + math.pi / 2) / math.pi)    # colour by height, so the loop is seamless
            c = c if front else tuple(int(v * 0.35) for v in c)
            d.line([tuple(pr[i]), tuple(pr[i + 1])], fill=c, width=w)
    return _glow(img, size / 120)


def cube(p, size, color, text):
    img = Image.new("RGB", (size, size))
    d = ImageDraw.Draw(img)
    v = np.array([[x, y, z] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)], np.float32)
    edges = [(a, b) for a in range(8) for b in range(a + 1, 8) if np.sum(np.abs(v[a] - v[b])) == 2]
    for k, sc in enumerate((1.0, 0.5)):
        pts = _rot(v * sc, TAU * p, TAU * p, 0.0 if k == 0 else TAU * p)
        pr, _ = _project(pts, size, size * 0.22)
        for i, (a, b) in enumerate(edges):
            c = _col(color, i / 12 + p) if k == 0 else _col(color, i / 12 + p + 0.5)
            d.line([tuple(pr[a]), tuple(pr[b])], fill=c, width=max(2, size // 120))
        for q in pr:
            r = size / 90
            d.ellipse([q[0] - r, q[1] - r, q[0] + r, q[1] + r], fill=(255, 255, 255))
    return _glow(img, size / 100)


_GAL = None


def galaxy(p, size, color, text):
    global _GAL
    if _GAL is None:
        rng = np.random.default_rng(7)
        n = 1500                                 # one arm, copied 3 times -> rotating 1/3 turn loops perfectly
        r1 = rng.power(0.55, n)
        th1 = r1 * 4.2 + rng.normal(0, 0.28, n) * (1.2 - r1)
        br1 = rng.uniform(0.7, 1.0, n)
        h1 = rng.uniform(0, 1, n)
        r = np.tile(r1, 3)
        th = np.concatenate([th1 + k * TAU / 3 for k in range(3)])
        _GAL = (r, th, np.tile(br1, 3), np.tile(h1, 3))
    r, th, br, hue = _GAL
    a = th + p * TAU / 3                     # rotate one arm spacing per loop
    cx = size / 2
    x = cx + np.cos(a) * r * size * 0.46
    y = cx + np.sin(a) * r * size * 0.46
    arr = np.zeros((size, size, 3), np.float32)
    xi, yi = np.clip(x.astype(int), 0, size - 1), np.clip(y.astype(int), 0, size - 1)
    if color is None:
        cols = np.array([_rainbow(0.55 + 0.35 * rr + 0.1 * h) for rr, h in zip(r, hue)], np.float32)
    else:
        base = np.array(color, np.float32)
        cols = base[None, :] * 0.7 + 255 * 0.3 * (1 - r[:, None])
    np.add.at(arr, (yi, xi), cols * br[:, None] * 1.6)
    # fat dots so the arms survive the fan's coarse LEDs
    img0 = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(3))
    arr = np.asarray(img0).astype(np.float32)
    core = np.exp(-(((np.arange(size) - cx) / (size * 0.045)) ** 2))
    arr += (core[:, None] * core[None, :])[..., None] * np.array([255, 230, 200], np.float32) * 0.9
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    return _glow(img, size / 200, 1.3)


def helix(p, size, color, text):
    img = Image.new("RGB", (size, size))
    d = ImageDraw.Draw(img)
    n = 26
    amp = size * 0.18
    for i in range(n):
        y = size * 0.1 + i * size * 0.8 / (n - 1)
        ph = i * 0.45 - p * TAU
        x1 = size / 2 + math.sin(ph) * amp
        x2 = size / 2 + math.sin(ph + math.pi) * amp
        z1 = math.cos(ph)
        c1 = _col(color, i / n)
        c2 = _col(color, i / n + 0.5) if color is None else (255, 255, 255)
        d.line([(x1, y), (x2, y)], fill=tuple(int(v * 0.45) for v in c1), width=max(1, size // 200))
        for (x, c, z) in ((x1, c1, z1), (x2, c2, -z1)):
            r = size / 60 * (1.0 + 0.35 * z)
            cc = c if z > 0 else tuple(int(v * 0.55) for v in c)
            d.ellipse([x - r, y - r, x + r, y + r], fill=cc)
    return _glow(img, size / 110)


def rings(p, size, color, text):
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    r = np.hypot(xx - size / 2, yy - size / 2) / (size / 2)
    k = 6
    ph = (r * k - p) % 1.0
    band = np.exp(-((ph - 0.5) / 0.07) ** 2) * (r < 1.0) * np.clip(r * 3, 0, 1)
    if color is None:
        hue = ((np.floor(r * k - p) + p) / k) % 1.0     # each ring keeps its colour as it moves out
        h6 = hue * 6
        rgb = np.stack([np.clip(np.abs(h6 - 3) - 1, 0, 1), np.clip(2 - np.abs(h6 - 2), 0, 1),
                        np.clip(2 - np.abs(h6 - 4), 0, 1)], -1)
    else:
        rgb = np.ones((size, size, 3), np.float32) * (np.array(color, np.float32) / 255)
    return Image.fromarray(np.clip(rgb * band[..., None] * 255, 0, 255).astype(np.uint8))


def equalizer(p, size, color, text):
    img = Image.new("RGB", (size, size))
    d = ImageDraw.Draw(img)
    n = 48
    for i in range(n):
        a = i / n * TAU
        h = (0.35 + 0.25 * math.sin(TAU * (p * 2 + i * 3 / n)) + 0.2 * math.sin(TAU * (p * 3 - i * 5 / n))
             + 0.15 * math.sin(TAU * (p * 5 + i * 2 / n)))
        h = max(0.05, h)
        r0, r1 = size * 0.16, size * (0.18 + 0.28 * h)
        c = _col(color, i / n)
        d.line([(size / 2 + math.cos(a) * r0, size / 2 + math.sin(a) * r0),
                (size / 2 + math.cos(a) * r1, size / 2 + math.sin(a) * r1)], fill=c, width=max(3, size // 70))
    rr = size * (0.11 + 0.015 * math.sin(TAU * p * 4))
    d.ellipse([size / 2 - rr, size / 2 - rr, size / 2 + rr, size / 2 + rr], outline=_col(color, p), width=size // 80)
    return _glow(img, size / 130)


def heart(p, size, color, text):
    img = Image.new("RGB", (size, size))
    d = ImageDraw.Draw(img)
    q = p * 2 % 1.0

    def bump(c):                     # circular distance -> smooth across the loop point
        dd = min(abs(q - c), 1 - abs(q - c))
        return math.exp(-dd * dd / 0.004)
    beat = 1.0 + 0.12 * bump(0.1) + 0.06 * bump(0.28)
    t = np.linspace(0, TAU, 200)
    x = 16 * np.sin(t) ** 3
    y = 13 * np.cos(t) - 5 * np.cos(2 * t) - 2 * np.cos(3 * t) - np.cos(4 * t)
    s = size * 0.022 * beat
    pts = list(zip(size / 2 + x * s, size / 2 - y * s - size * 0.02))
    c = color or (255, 40, 90)
    d.polygon(pts, fill=tuple(int(v * 0.25) for v in c))
    d.line(pts + [pts[0]], fill=c, width=max(3, size // 60))
    return _glow(img, size / 70, 1.2)


def plasma(p, size, color, text):
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32) / size * 2 - 1
    r = np.hypot(xx, yy)
    t = p * TAU
    v = (np.sin(xx * 5 + t) + np.sin(yy * 4 - t) + np.sin((xx + yy) * 4 + t) + np.sin(r * 9 - 2 * t)) / 4
    mask = np.clip((0.95 - r) * 12, 0, 1)
    if color is None:
        rgb = np.stack([np.sin(v * math.pi + 0), np.sin(v * math.pi + 2.1), np.sin(v * math.pi + 4.2)], -1) * 0.5 + 0.5
    else:
        rgb = (np.array(color, np.float32) / 255)[None, None, :] * (0.5 + 0.5 * v)[..., None]
    return Image.fromarray(np.clip(rgb * mask[..., None] * 255, 0, 255).astype(np.uint8))


_STARS = None


def warp(p, size, color, text):
    global _STARS
    if _STARS is None:
        rng = np.random.default_rng(3)
        _STARS = (rng.uniform(-1, 1, 500), rng.uniform(-1, 1, 500), rng.uniform(0, 1, 500))
    sx, sy, sz = _STARS
    img = Image.new("RGB", (size, size))
    d = ImageDraw.Draw(img)
    for x, y, z0 in zip(sx, sy, sz):
        z = (z0 - p) % 1.0 + 0.02
        z2 = z + 0.06
        a = (size / 2 + x / z * size * 0.08, size / 2 + y / z * size * 0.08)
        b = (size / 2 + x / z2 * size * 0.08, size / 2 + y / z2 * size * 0.08)
        br = max(0.0, min(1.0, 1.2 - z))
        c = _col(color, z0) if color else (200, 220, 255)
        d.line([a, b], fill=tuple(int(v * br) for v in c), width=max(1, int(3 * br)))
    return img


def neon_text(p, size, color, text):
    text = (text or "HELLO").strip() or "HELLO"
    img = Image.new("RGB", (size, size))
    d = ImageDraw.Draw(img)
    lines = text.split("\\n") if "\\n" in text else text.splitlines() or [text]
    longest = max(len(line) for line in lines)
    px = int(min(size * 0.55 / max(1, len(lines)), size * 1.45 / max(3, longest)))
    f = _font(px)
    pulse = 0.85 + 0.15 * math.sin(p * TAU * 2)
    total_h = len(lines) * px * 1.15
    for i, line in enumerate(lines):
        bb = d.textbbox((0, 0), line, font=f)
        x = size / 2 - (bb[2] - bb[0]) / 2 - bb[0]
        y = size / 2 - total_h / 2 + i * px * 1.15 - bb[1] + (px * 1.15 - (bb[3] - bb[1])) / 2
        c = _col(color, i / max(1, len(lines)) + p)
        d.text((x, y), line, font=f, fill=tuple(int(v * pulse) for v in c))
    # orbiting dots
    for k in range(3):
        a = p * TAU + k * TAU / 3
        r = size * 0.44
        q = (size / 2 + math.cos(a) * r, size / 2 + math.sin(a) * r)
        rr = size / 55
        d.ellipse([q[0] - rr, q[1] - rr, q[0] + rr, q[1] + rr], fill=_col(color, k / 3 + p))
    return _glow(img, size / 110)


EFFECTS = {
    "Neon text": (neon_text, True, (255, 60, 200), 4.0),
    "Spinning globe": (globe, False, (40, 220, 255), 4.0),
    "Wireframe cube": (cube, False, None, 6.0),
    "Galaxy": (galaxy, False, None, 6.0),
    "DNA helix": (helix, False, None, 3.0),
    "Neon rings": (rings, False, None, 2.0),
    "Equalizer": (equalizer, False, None, 4.0),
    "Heartbeat": (heart, False, (255, 40, 90), 2.0),
    "Plasma orb": (plasma, False, None, 6.0),
    "Warp speed": (warp, False, None, 2.0),
}


def render(name: str, p: float, size: int, color=None, text: str = "") -> Image.Image:
    fn = EFFECTS[name][0]
    return fn(p % 1.0, size, color, text)


def write_effect(name: str, out_dir: str, seconds: float, color=None, text: str = "", size: int = 480,
                 progress=None, cancel=lambda: False) -> str:
    """Render an effect to an MP4 (20 fps) and return its path."""
    from .media import NO_WINDOW, ffmpeg_exe
    os.makedirs(out_dir, exist_ok=True)
    slug = (text[:12] if (EFFECTS[name][1] and text) else name).strip()
    slug = "".join(ch if ch.isalnum() else "_" for ch in slug).strip("_") or "effect"
    path = os.path.join(out_dir, f"{slug}_{time.strftime('%H%M%S')}.mkv")      # FFV1 = lossless, LGPL
    # the loop length is the effect's own period; repeat it to fill the requested time
    period = EFFECTS[name][3]
    n_loop = max(1, int(round(period * ff.FPS)))
    loops = max(1, int(round(seconds / period)))
    frames = []
    for k in range(n_loop):
        if cancel():
            raise RuntimeError("Cancelled")
        frames.append(np.asarray(render(name, k / n_loop, size, color, text)))
        if progress:
            progress(k + 1, n_loop)
    cmd = [ffmpeg_exe(), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size}x{size}",
           "-r", str(ff.FPS), "-i", "-", "-c:v", "ffv1", "-level", "3", "-pix_fmt", "yuv444p", path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    for _ in range(loops):
        for fr in frames:
            proc.stdin.write(fr.tobytes())
    proc.stdin.close()
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.read().decode("utf-8", "replace")[-300:])
    return path
