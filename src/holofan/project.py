"""Project model: clips, timeline maths, frame rendering and audio mixing."""
from __future__ import annotations

import math
import uuid
from dataclasses import asdict, dataclass, field, fields

import numpy as np
from PIL import Image

from . import fanformat as ff
from .media import MediaSource

FPS = ff.FPS
SPF = ff.AUDIO_BYTES_PER_FRAME   # audio samples per frame


@dataclass
class Clip:
    source_path: str
    name: str = ""
    uid: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    # timing
    trim_in: float = 0.0
    trim_out: float = -1.0          # -1 = end of media
    still_duration: float = 5.0
    speed: float = 1.0
    reverse: bool = False
    boomerang: bool = False
    repeat: int = 1
    # colour
    brightness: int = 0             # -100..100
    contrast: int = 0
    saturation: int = 0
    hue: int = 0                    # -180..180
    black_cutoff: int = 0           # 0..100
    keep_black: bool = True
    bg_remove: bool = False         # turn a solid background colour off (black)
    bg_color: str = "#ffffff"
    bg_tol: int = 30                # 0..100 how close a colour must be to count as background
    smart_cut: bool = False         # AI cut-out: keep only the subject
    smart_mode: str = "person"      # person | object
    smart_edge: int = 0             # -50 tighter .. +50 looser
    # framing
    fit: str = "fit"                # fit | fill | stretch | circle
    zoom: float = 100.0             # percent
    pan_x: float = 0.0              # percent of canvas
    pan_y: float = 0.0
    rotate: float = 0.0
    spin: float = 0.0               # degrees per second
    flip_h: bool = False
    flip_v: bool = False
    # transitions
    fade_in: float = 0.0
    fade_out: float = 0.0
    transition: str = "cut"         # cut | crossfade | black  (from the previous clip)
    transition_dur: float = 0.5
    # audio
    mute: bool = False
    volume: int = 100

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


@dataclass
class ProjectSettings:
    device: str = ff.DEFAULT_DEVICE.name
    smooth: bool = True
    gamma: bool = True
    master_brightness: int = 100     # percent
    loop_preview: bool = True


# ---------------------------------------------------------------- per-clip frame sequences
def clip_source_range(clip: Clip, src: MediaSource):
    n = src.frame_count
    if src.is_still or n <= 1:
        return 0, 1
    a = int(round(max(0.0, clip.trim_in) * FPS))
    b = n if clip.trim_out is None or clip.trim_out < 0 else int(round(clip.trim_out * FPS))
    a = max(0, min(a, n - 1))
    b = max(a + 1, min(b, n))
    return a, b


def clip_sequence(clip: Clip, src: MediaSource | None) -> np.ndarray:
    """Source frame index for every output frame of this clip."""
    if src is None or not src.ready:
        return np.zeros(max(1, int(round(clip.still_duration * FPS))), np.int64)
    if src.is_still or src.frame_count <= 1:
        return np.zeros(max(1, int(round(clip.still_duration * FPS))), np.int64)
    a, b = clip_source_range(clip, src)
    speed = max(0.05, float(clip.speed))
    n_out = max(1, int(math.ceil((b - a) / speed)))
    seq = a + np.floor(np.arange(n_out) * speed).astype(np.int64)
    seq = np.clip(seq, a, b - 1)
    if clip.reverse:
        seq = seq[::-1]
    if clip.boomerang and len(seq) > 2:
        seq = np.concatenate([seq, seq[-2:0:-1]])
    reps = max(1, int(clip.repeat))
    if reps > 1:
        seq = np.tile(seq, reps)
    return seq


def clip_audio(clip: Clip, src: MediaSource | None, n_frames: int) -> np.ndarray | None:
    """Float32 audio (-1..1) of exactly n_frames * SPF samples, or None if silent."""
    if src is None or src.audio is None or clip.mute or clip.volume <= 0 or src.is_still:
        return None
    a, b = clip_source_range(clip, src)
    sa, sb = a * SPF, min(len(src.audio), b * SPF)
    if sb - sa < 2:
        return None
    base = (src.audio[sa:sb].astype(np.float32) - 128.0) / 128.0
    speed = max(0.05, float(clip.speed))
    n_one = int(math.ceil((b - a) / speed)) * SPF
    pos = np.minimum((np.arange(n_one) * speed).astype(np.int64), len(base) - 1)
    one = base[pos]
    if clip.reverse:
        one = one[::-1]
    if clip.boomerang:
        one = np.concatenate([one, one[::-1][SPF:-SPF] if len(one) > 2 * SPF else one[::-1]])
    reps = max(1, int(clip.repeat))
    out = np.tile(one, reps) if reps > 1 else one
    total = n_frames * SPF
    if len(out) < total:
        out = np.pad(out, (0, total - len(out)))
    return out[:total] * (clip.volume / 100.0)


# ---------------------------------------------------------------- image processing
LOOK_KEYS = ["brightness", "contrast", "saturation", "hue", "black_cutoff", "keep_black", "bg_remove", "bg_color",
             "bg_tol", "smart_cut", "smart_mode", "smart_edge", "fit", "zoom", "pan_x", "pan_y", "rotate", "spin", "flip_h", "flip_v"]


def hex_to_rgb(h: str):
    h = (h or "#000000").lstrip("#")
    try:
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return (0, 0, 0)


def _adjust_colors(arr: np.ndarray, clip: Clip) -> np.ndarray:
    """arr: HxWx3 uint8 -> uint8 with brightness / contrast / saturation / hue / black cutoff."""
    need = (clip.brightness or clip.contrast or clip.saturation or clip.hue or clip.black_cutoff
            or clip.bg_remove)
    if not need:
        return arr
    orig_max = arr.max(axis=2) if clip.keep_black else None
    f = arr.astype(np.float32)
    if clip.bg_remove:
        key = np.array(hex_to_rgb(clip.bg_color), np.float32)
        d = np.abs(f - key).max(axis=2)                       # distance to the background colour
        t = max(1.0, clip.bg_tol * 2.55)
        soft = max(6.0, t * 0.35)
        alpha = np.clip((d - (t - soft)) / soft, 0.0, 1.0)     # soft edge, no jaggies
        f = f * alpha[..., None]
        if orig_max is not None:
            orig_max = np.where(alpha <= 0.0, 0, orig_max)
    if clip.hue:
        th = math.radians(clip.hue)
        c, s = math.cos(th), math.sin(th)
        # rotate hue in YIQ space
        to_yiq = np.array([[0.299, 0.587, 0.114], [0.596, -0.274, -0.322], [0.211, -0.523, 0.312]], np.float32)
        to_rgb = np.linalg.inv(to_yiq).astype(np.float32)
        rot = np.array([[1, 0, 0], [0, c, -s], [0, s, c]], np.float32)
        m = to_rgb @ rot @ to_yiq
        f = f @ m.T
    if clip.saturation:
        lum = f @ np.array([0.299, 0.587, 0.114], np.float32)
        f = lum[..., None] + (f - lum[..., None]) * (1.0 + clip.saturation / 100.0)
    if clip.contrast:
        k = 1.0 + clip.contrast / 100.0
        if k > 1:
            k = 1 + (k - 1) * 2
        f = (f - 128.0) * k + 128.0
    if clip.brightness:
        f = f * (1.0 + clip.brightness / 100.0)
    if clip.black_cutoff:
        thr = clip.black_cutoff * 1.6
        mx = f.max(axis=2)
        scale = np.clip((mx - thr) / np.maximum(255.0 - thr, 1), 0, None) * 255.0 / np.maximum(mx, 1)
        f = f * scale[..., None]
    out = np.clip(f, 0, 255).astype(np.uint8)
    if orig_max is not None:
        out[orig_max < 10] = 0                # background that was black stays black
    return out


def render_clip(clip: Clip, src: MediaSource | None, local_frame: int, src_index: int, size: int) -> np.ndarray:
    """Render one frame of a clip onto a black size x size canvas (RGB uint8)."""
    canvas = Image.new("RGB", (size, size), (0, 0, 0))
    if src is None or not src.ready:
        return np.asarray(canvas)
    img = src.get_frame(src_index)
    w, h = img.size
    if clip.fit == "fill":
        sx = sy = max(size / w, size / h)
    elif clip.fit == "stretch":
        sx, sy = size / w, size / h
    elif clip.fit == "circle":                    # whole picture inside the round fan, corners included
        sx = sy = size / math.hypot(w, h)
    else:
        sx = sy = min(size / w, size / h)
    z = max(0.01, clip.zoom / 100.0)
    tw, th = max(1, int(round(w * sx * z))), max(1, int(round(h * sy * z)))
    # never upscale more than needed: cap working size for speed
    cap = size * 3
    if tw > cap or th > cap:
        r = cap / max(tw, th)
        work = img.resize((max(1, int(tw * r)), max(1, int(th * r))), Image.BILINEAR)
        work_scale = 1 / r
    else:
        work = img.resize((tw, th), Image.BILINEAR if (tw > w or th > h) else Image.LANCZOS)
        work_scale = 1.0
    arr = np.asarray(work)
    if clip.smart_cut and src is not None:
        from . import smartcut
        m = smartcut.get_mask(src, src_index, clip.smart_mode)
        if m is not None:
            a = smartcut.alpha_for(m, work.size, clip.smart_edge)
            arr = (arr.astype(np.float32) * a[..., None]).astype(np.uint8)
    arr = _adjust_colors(arr, clip)
    work = Image.fromarray(arr)
    if clip.flip_h:
        work = work.transpose(Image.FLIP_LEFT_RIGHT)
    if clip.flip_v:
        work = work.transpose(Image.FLIP_TOP_BOTTOM)
    angle = clip.rotate + clip.spin * (local_frame / FPS)
    if angle % 360:
        work = work.rotate(angle, resample=Image.BILINEAR, expand=True, fillcolor=(0, 0, 0))
    if work_scale != 1.0:
        work = work.resize((max(1, int(work.width * work_scale)), max(1, int(work.height * work_scale))),
                           Image.BILINEAR)
    cx = size / 2 + clip.pan_x / 100.0 * size
    cy = size / 2 + clip.pan_y / 100.0 * size
    canvas.paste(work, (int(round(cx - work.width / 2)), int(round(cy - work.height / 2))))
    return np.asarray(canvas)


# ---------------------------------------------------------------- timeline
@dataclass
class Segment:
    clip: Clip
    src: MediaSource | None
    seq: np.ndarray
    start: int            # global start frame
    length: int
    trans_in: int         # crossfade frames overlapping the previous clip
    black_in: int         # dip-to-black frames at the start (transition "black")
    black_out: int        # dip-to-black frames at the end (next clip's transition "black")

    @property
    def end(self):
        return self.start + self.length


class Timeline:
    def __init__(self, clips: list[Clip], sources: dict[str, MediaSource]):
        self.segments: list[Segment] = []
        pos = 0
        prev: Segment | None = None
        for c in clips:
            src = sources.get(c.source_path)
            seq = clip_sequence(c, src)
            n = len(seq)
            tin = black = 0
            if prev is not None and c.transition != "cut":
                d = int(round(max(0.0, c.transition_dur) * FPS))
                if c.transition == "crossfade":
                    tin = max(0, min(d, n // 2, prev.length // 2))
                else:
                    black = max(0, min(d // 2, n // 2))
                    prev.black_out = max(0, min(d // 2, prev.length // 2))
            start = pos - tin
            seg = Segment(c, src, seq, start, n, tin, black, 0)
            self.segments.append(seg)
            pos = start + n
            prev = seg
        self.total = max(1, pos) if self.segments else 0

    def smart_jobs(self):
        """[(src, frame indices, mode)] for clips that use the AI cut-out."""
        jobs = []
        for s in self.segments:
            if s.clip.smart_cut and s.src is not None and s.src.ready:
                jobs.append((s.src, np.unique(s.seq).tolist(), s.clip.smart_mode))
        return jobs

    def segment_at(self, frame: int):
        return [s for s in self.segments if s.start <= frame < s.end]

    def index_of(self, clip: Clip):
        for i, s in enumerate(self.segments):
            if s.clip is clip:
                return i
        return -1

    def _seg_frame(self, seg: Segment, frame: int, size: int) -> np.ndarray:
        k = frame - seg.start
        img = render_clip(seg.clip, seg.src, k, int(seg.seq[min(k, len(seg.seq) - 1)]), size)
        fac = self._fade(seg, k)
        if fac < 0.999:
            img = (img.astype(np.float32) * fac).astype(np.uint8)
        return img

    @staticmethod
    def _fade(seg: Segment, k: int) -> float:
        c = seg.clip
        fac = 1.0
        fi = int(round(c.fade_in * FPS)) + seg.black_in
        fo = int(round(c.fade_out * FPS)) + seg.black_out
        if fi > 0 and k < fi:
            fac = min(fac, (k + 1) / (fi + 1))
        if fo > 0 and k >= seg.length - fo:
            fac = min(fac, (seg.length - k) / (fo + 1))
        return max(0.0, min(1.0, fac))

    def render(self, frame: int, size: int) -> np.ndarray:
        segs = self.segment_at(frame)
        if not segs:
            return np.zeros((size, size, 3), np.uint8)
        if len(segs) == 1:
            return self._seg_frame(segs[0], frame, size)
        a, b = segs[0], segs[-1]
        k = frame - b.start
        alpha = (k + 1) / (b.trans_in + 1)
        ia = self._seg_frame(a, frame, size).astype(np.float32)
        ib = self._seg_frame(b, frame, size).astype(np.float32)
        return (ia * (1 - alpha) + ib * alpha).astype(np.uint8)

    def audio(self) -> np.ndarray | None:
        """Mixed project audio as uint8 (32 kHz) of total*SPF samples, or None if all silent."""
        if not self.total:
            return None
        mix = None
        for s in self.segments:
            a = clip_audio(s.clip, s.src, s.length)
            if a is None:
                continue
            env = np.ones(s.length, np.float32)
            for k in range(s.length):
                env[k] = self._fade(s, k)
            if s.trans_in:
                env[:s.trans_in] *= (np.arange(s.trans_in) + 1) / (s.trans_in + 1)
            nxt = self._next(s)
            if nxt is not None and nxt.trans_in:
                env[-nxt.trans_in:] *= 1 - (np.arange(nxt.trans_in) + 1) / (nxt.trans_in + 1)
            a = a * np.repeat(env, SPF)
            if mix is None:
                mix = np.zeros(self.total * SPF, np.float32)
            st = s.start * SPF
            mix[st:st + len(a)] += a[:max(0, len(mix) - st)]
        if mix is None:
            return None
        return np.clip(mix * 127.0 + 128.0, 0, 255).astype(np.uint8)

    def _next(self, seg):
        i = self.segments.index(seg)
        return self.segments[i + 1] if i + 1 < len(self.segments) else None


def canvas_size_for(dev: ff.Device) -> int:
    """Canvas resolution used to sample LEDs (LED pitch ~2-3 px)."""
    return int(max(240, min(720, dev.cols * 5)))


def fan_leds(canvas: np.ndarray, dev: ff.Device, settings: ProjectSettings) -> np.ndarray:
    leds = ff.canvas_to_leds(canvas, dev, smooth=settings.smooth)
    if settings.master_brightness != 100:
        leds = np.clip(leds.astype(np.float32) * (settings.master_brightness / 100.0), 0, 255).astype(np.uint8)
    return leds
