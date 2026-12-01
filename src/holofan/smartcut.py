"""Smart cut-out: an AI model finds the subject (a person, or any object) and everything else becomes black.

Models (U^2-Net family, Apache-2.0), run on the CPU with onnxruntime:
    person  -> u2net_human_seg.onnx   best for people / dancers
    object  -> u2netp.onnx            small general model for anything else
Masks are computed once per media frame, kept in memory and cached on disk, so each clip is analysed only once.
"""
from __future__ import annotations

import hashlib
import io
import os
import queue
import sys
import threading
import zipfile

import numpy as np
from PIL import Image

MODES = {
    # mode: (file, input size, mean, std, label)
    "person": ("u2net_human_seg.onnx", 320, (0.485, 0.456, 0.406), (0.229, 0.224, 0.225), "Person"),
    "object": ("u2netp.onnx", 320, (0.485, 0.456, 0.406), (0.229, 0.224, 0.225), "Object"),
}


def _app_dir() -> str:
    from .media import app_dir
    return app_dir()


def models_dir() -> str:
    cands = [os.path.join(_app_dir(), "models"),
             os.path.join(getattr(sys, "_MEIPASS", _app_dir()), "models"),
             os.environ.get("HOLOFAN_MODELS", "")]
    for c in cands:
        if c and os.path.isdir(c):
            return c
    return cands[0]


def available(mode: str = "person") -> bool:
    return os.path.isfile(os.path.join(models_dir(), MODES[mode][0]))


# ---------------------------------------------------------------- the model
_sessions: dict = {}
_sess_lock = threading.Lock()


def _session(mode: str):
    with _sess_lock:
        if mode not in _sessions:
            import onnxruntime as ort
            so = ort.SessionOptions()
            so.intra_op_num_threads = max(1, (os.cpu_count() or 4) - 1)
            so.log_severity_level = 3
            path = os.path.join(models_dir(), MODES[mode][0])
            if not os.path.isfile(path):
                raise RuntimeError(f"AI model missing: {path}")
            _sessions[mode] = ort.InferenceSession(path, so, providers=["CPUExecutionProvider"])
        return _sessions[mode]


def predict(img: Image.Image, mode: str) -> np.ndarray:
    """Subject mask (H x W uint8, 255 = subject) for one RGB picture."""
    _, size, mean, std, _ = MODES[mode]
    sess = _session(mode)
    a = np.asarray(img.convert("RGB").resize((size, size), Image.LANCZOS)).astype(np.float32)
    a = a / max(1.0, float(a.max()))
    a = (a - np.array(mean, np.float32)) / np.array(std, np.float32)
    a = a.transpose(2, 0, 1)[None].astype(np.float32)
    o = sess.run(None, {sess.get_inputs()[0].name: a})[0][0, 0]
    lo, hi = float(o.min()), float(o.max())
    o = (o - lo) / max(1e-6, hi - lo) if hi - lo > 0.05 else np.zeros_like(o)   # nothing found -> empty
    m = Image.fromarray((o * 255).astype(np.uint8)).resize(img.size, Image.BILINEAR)
    return np.asarray(m)


# ---------------------------------------------------------------- mask storage on a MediaSource
def _store(src) -> dict:
    if not hasattr(src, "_masks"):
        src._masks = {}            # mode -> {frame index: png bytes}
        src._mask_lock = threading.Lock()
    return src._masks


def get_mask(src, idx: int, mode: str) -> Image.Image | None:
    d = _store(src).get(mode)
    if not d:
        return None
    b = d.get(int(idx))
    if b is None:
        return None
    cache = getattr(src, "_mask_img_cache", None)
    if cache is None:
        cache = src._mask_img_cache = {}
    key = (mode, int(idx))
    im = cache.get(key)
    if im is None:
        im = Image.open(io.BytesIO(b))
        im.load()
        if len(cache) > 64:
            cache.clear()
        cache[key] = im
    return im


def missing(src, indices, mode: str) -> list[int]:
    d = _store(src).get(mode, {})
    return [int(i) for i in indices if int(i) not in d]


def progress_of(src, indices, mode: str) -> float:
    idx = set(int(i) for i in indices)
    if not idx:
        return 1.0
    d = _store(src).get(mode, {})
    return sum(1 for i in idx if i in d) / len(idx)


def _cache_file(src, mode: str) -> str:
    try:
        st = os.stat(src.path)
        key = f"{os.path.abspath(src.path)}|{st.st_size}|{st.st_mtime}|{mode}|{src.frame_count}"
    except OSError:
        key = f"{src.path}|{mode}|{src.frame_count}"
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:20]
    d = os.path.join(_app_dir(), "cache", "masks")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, h + ".zip")


def load_cache(src, mode: str):
    path = _cache_file(src, mode)
    if not os.path.exists(path):
        return
    d = _store(src).setdefault(mode, {})
    try:
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                if n.endswith(".png"):
                    d.setdefault(int(n[:-4]), z.read(n))
    except (OSError, zipfile.BadZipFile, ValueError):
        pass


def save_cache(src, mode: str):
    d = _store(src).get(mode)
    if not d:
        return
    path = _cache_file(src, mode)
    tmp = path + ".tmp"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
            for i, b in sorted(d.items()):
                z.writestr(f"{i}.png", b)
        os.replace(tmp, path)
    except OSError:
        pass


def compute(src, indices, mode: str, progress=None, cancel=lambda: False):
    """Analyse the given frames (skips ones already done; identical frames are analysed once)."""
    store = _store(src)
    if mode not in getattr(src, "_mask_loaded", set()):
        load_cache(src, mode)
        src._mask_loaded = getattr(src, "_mask_loaded", set()) | {mode}
    d = store.setdefault(mode, {})
    todo = missing(src, sorted(set(int(i) for i in indices)), mode)
    by_bytes: dict = {}
    for n, i in enumerate(todo, 1):
        if cancel() or getattr(src, "cancelled", False):
            break
        if i in d:
            continue
        raw = src.frames[min(i, len(src.frames) - 1)]
        hk = hashlib.md5(raw).digest()
        if hk in by_bytes:                         # GIFs repeat frames: reuse the mask
            d[i] = by_bytes[hk]
        else:
            m = predict(src.get_frame(i), mode)
            b = io.BytesIO()
            Image.fromarray(m).save(b, "PNG", compress_level=1)
            d[i] = by_bytes[hk] = b.getvalue()
        if progress:
            progress(n, len(todo))
    if todo:
        save_cache(src, mode)


def alpha_for(mask: Image.Image, size, edge: int) -> np.ndarray:
    """Soft 0..1 alpha from a mask; edge -50 (tighter) .. +50 (looser)."""
    m = np.asarray(mask.resize(size, Image.BILINEAR)).astype(np.float32) / 255.0
    t = 0.5 - edge / 120.0
    return np.clip((m - t) / 0.18 + 0.5, 0.0, 1.0)


# ---------------------------------------------------------------- background worker
class MaskWorker:
    """One background thread that analyses clips one after another."""

    def __init__(self, on_progress=None, on_done=None, on_error=None):
        self.q: queue.Queue = queue.Queue()
        self.pending: dict = {}           # (path, mode) -> (src, set(indices))
        self.lock = threading.Lock()
        self.on_progress, self.on_done, self.on_error = on_progress, on_done, on_error
        self.current = None
        threading.Thread(target=self._run, daemon=True).start()

    def request(self, src, indices, mode: str):
        if not src or not src.ready:
            return
        key = (src.path, mode)
        with self.lock:
            if key in self.pending:
                self.pending[key][1].update(int(i) for i in indices)
                return
            self.pending[key] = (src, set(int(i) for i in indices))
        self.q.put(key)

    def busy(self, path: str, mode: str) -> bool:
        with self.lock:
            return (path, mode) in self.pending

    def _run(self):
        while True:
            key = self.q.get()
            with self.lock:
                item = self.pending.get(key)
            if not item:
                continue
            src, idx = item
            self.current = key
            try:
                compute(src, idx, key[1],
                        progress=lambda n, t: self.on_progress and self.on_progress(key[0], key[1], n, t))
                # anything requested while we were busy?
                with self.lock:
                    more = missing(src, self.pending[key][1], key[1])
                if more:
                    compute(src, more, key[1])
            except Exception as e:  # noqa: BLE001
                if self.on_error:
                    self.on_error(key[0], key[1], str(e))
            finally:
                with self.lock:
                    self.pending.pop(key, None)
                self.current = None
                if self.on_done:
                    self.on_done(key[0], key[1])
