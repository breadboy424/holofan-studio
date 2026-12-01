"""
Hologram-fan .bin format, ported from 5D Displayer (F20AD.Utils.Bin + TcpServer.ConvertToFTLVWork).

File layout:
    header            (offset_image[b1^b2^b3] + 1) * 4 bytes, starts 0xEE, '<type digit>', rnd, rnd
    per frame:        rows * ceil(cols*3/8) * bits   bytes of bit-plane LED data
                      1600 bytes audio (unsigned 8-bit PCM, 32000 Hz mono => 20 fps)
    trailer           100000 zero bytes

LED data per row (one spoke angle):  for each bit plane (MSB first), for each LED from the
outer edge inward, three bits B, G, R.  Rows go counter-clockwise starting at 3 o'clock.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

import numpy as np

FPS = 20
AUDIO_RATE = 32000
AUDIO_BYTES_PER_FRAME = AUDIO_RATE // FPS  # 1600
TRAILER_BYTES = 100000

GAMMA_TAB = np.array([
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 3, 3, 3, 3, 3, 3, 4, 4, 4,
    4, 4, 4, 5, 5, 5, 6, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 12, 12, 13, 13, 14, 14, 15, 16, 17, 17, 18, 19,
    20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 40, 41, 43, 44, 45, 47, 49, 51, 53, 55,
    56, 58, 59, 61, 62, 63, 64, 66, 68, 70, 72, 74, 77, 79, 81, 83, 85, 88, 90, 93, 96, 98, 101, 103, 106, 108, 111, 114, 117, 120,
    123, 126, 130, 133, 136, 140, 143, 146, 150, 154, 157, 160, 164, 167, 170, 173, 176, 180, 183, 186, 188, 190, 192, 194, 196, 198, 200, 202, 204, 206,
    208, 210, 211, 213, 215, 216, 217, 218, 219, 220, 222, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 239, 240, 240,
    241, 242, 242, 243, 244, 244, 245, 246, 246, 247, 248, 248, 249, 249, 249, 250, 250, 250, 251, 251, 251, 251, 252, 252, 252, 252, 253, 253, 253, 253,
    253, 253, 254, 254, 254, 254, 254, 254, 255, 255, 255, 255, 255, 255, 255, 255,
], dtype=np.uint8)

# approximate inverse of the gamma table (for viewing / re-importing existing .bin files)
_inv = np.zeros(256, dtype=np.uint8)
_last = 0
for _v in range(256):
    _hits = np.nonzero(GAMMA_TAB == _v)[0]
    if len(_hits):
        _last = int(_hits.mean())
    _inv[_v] = _last
_inv[0] = 0          # LEDs that are off stay pure black
INV_GAMMA_TAB = _inv

OFFSET_IMAGE = [
    0, 192, 193, 1, 195, 3, 2, 194, 198, 6, 7, 199, 5, 197, 196, 4, 204, 12, 13, 205,
    15, 207, 206, 14, 10, 202, 203, 11, 201, 9, 8, 200, 216, 24, 25, 217, 27, 219, 218, 26,
    30, 222, 223, 31, 221, 29, 28, 220, 20, 212, 213, 21, 215, 23, 22, 214, 210, 18, 19, 211,
    17, 209, 208, 16, 240, 48, 49, 241, 51, 243, 242, 50, 54, 246, 247, 55, 245, 53, 52, 244,
    60, 252, 253, 61, 255, 63, 62, 254, 250, 58, 59, 251, 57, 249, 248, 56, 40, 232, 233, 41,
    235, 43, 42, 234, 238, 46, 47, 239, 45, 237, 236, 44, 228, 36, 37, 229, 39, 231, 230, 38,
    34, 226, 227, 35, 225, 33, 32, 224, 160, 96, 97, 161, 99, 163, 162, 98, 102, 166, 167, 103,
    165, 101, 100, 164, 108, 172, 173, 109, 175, 111, 110, 174, 170, 106, 107, 171, 105, 169, 168, 104,
    120, 184, 185, 121, 187, 123, 122, 186, 190, 126, 127, 191, 125, 189, 188, 124, 180, 116, 117, 181,
    119, 183, 182, 118, 114, 178, 179, 115, 177, 113, 112, 176, 80, 144, 145, 81, 147, 83, 82, 146,
    150, 86, 87, 151, 85, 149, 148, 84, 156, 92, 93, 157, 95, 159, 158, 94, 90, 154, 155, 91,
    153, 89, 88, 152, 136, 72, 73, 137, 75, 139, 138, 74, 78, 142, 143, 79, 141, 77, 76, 140,
    68, 132, 133, 69, 135, 71, 70, 134, 130, 66, 67, 131, 65, 129, 128, 64,
]


@dataclass(frozen=True)
class Device:
    type_id: int        # 5D Displayer DEVICETYPE
    name: str
    rows: int           # spokes per revolution
    cols: int           # LEDs along the blade (radius)
    bits: int           # colour depth per channel
    rotate: bool        # True = round fan, False = 360 cylinder (rectangular)

    @property
    def row_bytes(self) -> int:
        return math.ceil(self.cols * 3 / 8) * self.bits

    @property
    def video_bytes(self) -> int:
        return self.rows * self.row_bytes

    @property
    def frame_bytes(self) -> int:
        return self.video_bytes + AUDIO_BYTES_PER_FRAME


# Same order as the device dropdown in 5D Displayer (type id = dropdown ID + 1)
DEVICES = [
    Device(7, "F-Mini11", 300, 48, 5, True),
    Device(4, "F-Mini18", 360, 80, 5, True),
    Device(9, "F-Mini20", 360, 96, 5, True),
    Device(1, "F1", 520, 116, 6, True),
    Device(2, "F2", 520, 144, 6, True),
    Device(3, "F3", 520, 200, 6, True),
    Device(10, "F4", 450, 171, 6, True),
    Device(11, "F5", 520, 133, 6, True),
    Device(5, "F-360A", 520, 80, 6, False),
    Device(6, "F-360B", 520, 144, 6, False),
    Device(8, "F-360C", 520, 200, 6, False),
]
DEVICE_BY_NAME = {d.name: d for d in DEVICES}
DEVICE_BY_TYPE = {d.type_id: d for d in DEVICES}
DEFAULT_DEVICE = DEVICE_BY_NAME["F-Mini11"]


def header_length_from_bytes(b1: int, b2: int, b3: int) -> int:
    return (OFFSET_IMAGE[(b1 ^ b2 ^ b3) & 0xFF] + 1) * 4


def make_header(dev: Device, rnd: random.Random | None = None, r1: int | None = None, r2: int | None = None) -> bytes:
    rnd = rnd or random.Random()
    b1 = ord(str(dev.type_id)[0])     # 5D Displayer writes only the first UTF-8 byte of the number
    b2 = rnd.randrange(255) if r1 is None else r1
    b3 = rnd.randrange(255) if r2 is None else r2
    n = header_length_from_bytes(b1, b2, b3)
    arr = bytearray(n)
    arr[0], arr[1], arr[2], arr[3] = 238, b1, b2, b3
    for i in range(4, n):
        arr[i] = arr[i - 1] ^ OFFSET_IMAGE[i % 255]
    return bytes(arr)


# ---------------------------------------------------------------- sampling maps
_map_cache: dict = {}


def sample_map(dev: Device, size: int, smooth: bool):
    """Return (ys, xs, valid) index arrays of shape (S, rows, cols) into a size x size canvas.
    S = 1 for exact 5D Displayer sampling, 4 for smoothed (supersampled) sampling."""
    key = (dev, size, smooth)
    if key in _map_cache:
        return _map_cache[key]
    rows, cols = dev.rows, dev.cols
    if dev.rotate:
        r0 = (size - 4) / 2.0
        step = r0 / cols
        cx = cy = size // 2
        if smooth:
            subs = [(-0.25, -0.25), (-0.25, 0.25), (0.25, -0.25), (0.25, 0.25)]
        else:
            subs = [(0.0, 0.0)]
        ys_l, xs_l = [], []
        astep = 360.0 / rows
        # 5D Displayer accumulates angle and radius step by step; replicate exactly
        acc_ang = np.zeros(rows)
        a = 0.0
        for i in range(rows):
            acc_ang[i] = a
            a += astep
        acc_r = np.zeros(cols)
        rr = r0
        for j in range(cols):
            acc_r[j] = rr
            rr -= step
        for da, dr in subs:
            ang = acc_ang + da * astep
            rad = ang * math.pi / 180.0
            r = acc_r - dr * step
            x = (r[None, :] * np.cos(rad)[:, None] + cx)
            y = (cy - r[None, :] * np.sin(rad)[:, None])
            x = np.trunc(x).astype(np.int64)
            y = np.trunc(y).astype(np.int64)
            xs_l.append(x)
            ys_l.append(y)
        xs = np.stack(xs_l)
        ys = np.stack(ys_l)
        valid = (xs > 0) & (xs < size) & (ys > 0) & (ys < size)
        # 5D Displayer reads pixel (x-1, y-1)
        xs = np.clip(xs - 1, 0, size - 1)
        ys = np.clip(ys - 1, 0, size - 1)
    else:
        # 360 cylinder: rectangular strip, width x width/3, centred vertically
        width = size
        h = width // 3
        y2 = (size - h) // 2 + 1
        sx = width / rows
        sy = h / cols
        subs = [(0.25, 0.25), (0.25, 0.75), (0.75, 0.25), (0.75, 0.75)] if smooth else [(0.0, 0.0)]
        xs_l, ys_l = [], []
        for di, dj in subs:
            x = np.trunc((np.arange(rows) + di) * sx).astype(np.int64) + 1
            y = np.trunc((np.arange(cols) + dj) * sy).astype(np.int64) + y2 + 1
            xs_l.append(np.broadcast_to(x[:, None], (rows, cols)))
            ys_l.append(np.broadcast_to(y[None, :], (rows, cols)))
        xs = np.stack(xs_l)
        ys = np.stack(ys_l)
        valid = (xs > 0) & (xs < width) & (ys > 0) & (ys < width)
        xs = np.clip(xs - 1, 0, size - 1)
        ys = np.clip(ys - 1, 0, size - 1)
    res = (ys, xs, valid)
    _map_cache[key] = res
    return res


def canvas_to_leds(canvas_rgb: np.ndarray, dev: Device, smooth: bool = True) -> np.ndarray:
    """canvas (size, size, 3) uint8 RGB -> (rows, cols, 3) uint8 RGB LED colours (no gamma)."""
    size = canvas_rgb.shape[0]
    ys, xs, valid = sample_map(dev, size, smooth)
    px = canvas_rgb[ys, xs].astype(np.uint16)            # (S, rows, cols, 3)
    px[~valid] = 0
    if px.shape[0] == 1:
        return px[0].astype(np.uint8)
    return (px.sum(axis=0) // px.shape[0]).astype(np.uint8)


def leds_to_bin(leds_rgb: np.ndarray, dev: Device, gamma: bool = True) -> bytes:
    """(rows, cols, 3) RGB -> packed bit-plane bytes for one frame (video part only)."""
    if gamma:
        leds_rgb = GAMMA_TAB[leds_rgb]
    bgr = leds_rgb[:, :, ::-1]                            # file order is B, G, R
    rows, cols, bits = dev.rows, dev.cols, dev.bits
    flat = bgr.reshape(rows, cols * 3)                   # (rows, cols*3)
    pad = (8 - (cols * 3) % 8) % 8
    planes = []
    for j in range(bits):
        mask = 128 >> j
        p = (flat & mask) != 0                           # (rows, cols*3)
        if pad:
            p = np.concatenate([np.zeros((rows, pad), bool), p], axis=1)
        planes.append(p)
    allbits = np.stack(planes, axis=1)                   # (rows, bits, padded)
    return np.packbits(allbits.reshape(rows, -1), axis=1).tobytes()


def bin_to_leds(data: bytes, dev: Device) -> np.ndarray:
    """Inverse of leds_to_bin -> (rows, cols, 3) RGB (gamma-encoded values, low bits zero)."""
    rows, cols, bits = dev.rows, dev.cols, dev.bits
    pad = (8 - (cols * 3) % 8) % 8
    arr = np.frombuffer(data[:dev.video_bytes], dtype=np.uint8).reshape(rows, dev.row_bytes)
    b = np.unpackbits(arr, axis=1).reshape(rows, bits, cols * 3 + pad)[:, :, pad:]
    val = np.zeros((rows, cols * 3), np.uint16)
    for j in range(bits):
        val |= b[:, j, :].astype(np.uint16) << (7 - j)
    bgr = val.reshape(rows, cols, 3).astype(np.uint8)
    return bgr[:, :, ::-1].copy()


# ---------------------------------------------------------------- fan simulation (for preview)
_sim_cache: dict = {}


def fan_sim_map(dev: Device, size: int):
    """For each pixel of a size x size preview, index (row, col) of the LED drawn there, or -1."""
    key = (dev, size)
    if key in _sim_cache:
        return _sim_cache[key]
    c = (size - 1) / 2.0
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float64)
    if dev.rotate:
        dx = xx - c
        dy = c - yy
        r = np.sqrt(dx * dx + dy * dy) / (size / 2.0) * dev.cols   # 0..cols at edge
        ang = (np.degrees(np.arctan2(dy, dx)) + 360.0) % 360.0
        row = np.round(ang / (360.0 / dev.rows)).astype(np.int64) % dev.rows
        col = np.floor(dev.cols - r).astype(np.int64)
        inside = (r < dev.cols) & (r > 0.6)
        # small dark gaps between LED rings for a "real LED" look
        frac = (dev.cols - r) - np.floor(dev.cols - r)
        ring = (frac > 0.12) | (size < 200)
        ok = inside & (col >= 0) & (col < dev.cols)
        idx = np.where(ok, row * dev.cols + np.clip(col, 0, dev.cols - 1), -1)
        dim = np.where(ok & ~ring, 0.55, 1.0)
    else:
        h = size // 3
        top = (size - h) // 2
        row = np.floor(xx / size * dev.rows).astype(np.int64)
        col = np.floor((yy - top) / h * dev.cols).astype(np.int64)
        ok = (col >= 0) & (col < dev.cols) & (row >= 0) & (row < dev.rows)
        idx = np.where(ok, row * dev.cols + np.clip(col, 0, dev.cols - 1), -1)
        dim = np.ones_like(xx)
    res = (idx, dim.astype(np.float32))
    _sim_cache[key] = res
    return res


def leds_to_sim(leds_rgb: np.ndarray, dev: Device, size: int) -> np.ndarray:
    idx, dim = fan_sim_map(dev, size)
    flat = leds_rgb.reshape(-1, 3)
    out = flat[np.clip(idx, 0, None)].astype(np.float32)
    out *= dim[..., None]
    out[idx < 0] = 0
    return out.astype(np.uint8)


def leds_to_canvas(leds_rgb: np.ndarray, dev: Device, size: int) -> np.ndarray:
    """Smooth reconstruction of an LED frame onto a square canvas (used to re-import .bin files)."""
    idx, _ = fan_sim_map(dev, size)
    flat = leds_rgb.reshape(-1, 3)
    out = flat[np.clip(idx, 0, None)].copy()
    out[idx < 0] = 0
    return out


# ---------------------------------------------------------------- reading existing .bin files
def read_bin_info(path: str):
    """Return (device, header_len, frame_count) for a 5D-Displayer-style .bin file."""
    import os
    with open(path, "rb") as f:
        head = f.read(4)
    if len(head) < 4 or head[0] != 238:
        raise ValueError("Not a hologram-fan .bin file (bad magic byte).")
    type_ch = chr(head[1])
    hlen = header_length_from_bytes(head[1], head[2], head[3])
    candidates = [d for d in DEVICES if str(d.type_id)[0] == type_ch]
    if not candidates:
        raise ValueError(f"Unknown device type '{type_ch}'.")
    size = os.path.getsize(path)
    body = size - hlen
    best = None
    for d in candidates:
        for trailer in (TRAILER_BYTES, 0):
            n, rem = divmod(body - trailer, d.frame_bytes)
            if n >= 1 and rem == 0:
                best = (d, hlen, n)
                break
        if best:
            break
    if best is None:
        d = candidates[0]
        best = (d, hlen, max(1, (body - TRAILER_BYTES) // d.frame_bytes))
    return best


def read_bin_frames(path: str):
    """Yield (leds_rgb, audio_bytes) for every frame."""
    dev, hlen, n = read_bin_info(path)
    with open(path, "rb") as f:
        f.seek(hlen)
        for _ in range(n):
            chunk = f.read(dev.frame_bytes)
            if len(chunk) < dev.frame_bytes:
                break
            yield bin_to_leds(chunk, dev), chunk[dev.video_bytes:]
