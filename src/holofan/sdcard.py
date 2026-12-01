"""Finding the fan's micro SD card and the .bin files on it."""
from __future__ import annotations

import ctypes
import os
import shutil
import string
import subprocess
from collections import Counter
from dataclasses import dataclass

from . import fanformat as ff

DRIVE_REMOVABLE = 2


@dataclass
class Drive:
    root: str          # "E:\\"
    label: str
    free: int
    total: int

    @property
    def letter(self) -> str:
        return self.root[:2]

    def title(self) -> str:
        lab = f" ({self.label})" if self.label else ""
        return f"{self.letter}{lab}"


@dataclass
class CardFile:
    path: str
    size: int
    device: str | None       # fan model name, or None if not a fan .bin
    frames: int
    mtime: float

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    @property
    def seconds(self) -> float:
        return self.frames / ff.FPS


def removable_drives() -> list[Drive]:
    out = []
    fake = os.environ.get("HOLOFAN_FAKE_SD")       # for testing without a card reader
    if fake and os.path.isdir(fake):
        du = shutil.disk_usage(fake)
        out.append(Drive(os.path.join(fake, ""), "TEST CARD", du.free, du.total))
    if os.name != "nt":
        return out
    k32 = ctypes.windll.kernel32
    old = k32.SetErrorMode(1)          # no "insert a disk" popups for empty card readers
    try:
        mask = k32.GetLogicalDrives()
        for i, letter in enumerate(string.ascii_uppercase):
            if not mask & (1 << i):
                continue
            root = f"{letter}:\\"
            if k32.GetDriveTypeW(ctypes.c_wchar_p(root)) != DRIVE_REMOVABLE:
                continue
            name = ctypes.create_unicode_buffer(261)
            fs = ctypes.create_unicode_buffer(261)
            ok = k32.GetVolumeInformationW(ctypes.c_wchar_p(root), name, 261, None, None, None, fs, 261)
            if not ok:
                continue                 # reader with no card in it
            try:
                du = shutil.disk_usage(root)
                free, total = du.free, du.total
            except OSError:
                continue
            out.append(Drive(root, name.value, free, total))
    finally:
        k32.SetErrorMode(old)
    return out


def list_card_files(root: str) -> list[CardFile]:
    """.bin files in the card's root and one folder level down."""
    files = []
    dirs = [root]
    try:
        for e in os.scandir(root):
            if e.is_dir() and not e.name.startswith((".", "$", "System Volume", REORDER_TMP)):
                dirs.append(e.path)
    except OSError:
        pass
    for d in dirs:
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            if not e.is_file() or not e.name.lower().endswith(".bin") or e.name.startswith("._"):
                continue
            st = e.stat()
            dev, frames = None, 0
            try:
                dv, _, frames = ff.read_bin_info(e.path)
                dev = dv.name
            except Exception:  # noqa: BLE001
                pass
            files.append(CardFile(e.path, st.st_size, dev, frames, st.st_mtime))
    files.sort(key=lambda f: f.name.lower())
    return files


def best_folder(root: str, files: list[CardFile] | None = None) -> str:
    """Where new videos should go: the folder that already holds the fan's videos (usually the root)."""
    files = files if files is not None else list_card_files(root)
    fan = [os.path.dirname(f.path) for f in files if f.device]
    if fan:
        return Counter(fan).most_common(1)[0][0]
    return root


# ---------------------------------------------------------------- play order
# Fans like these play either in file-name order or in the order the files are stored in the card's folder
# (FAT directory order). Reordering does both: numbered names (01…, 02…) AND the stored order.
_NUM = __import__("re").compile(r"^\d{2}")
REORDER_TMP = "_holofan_reorder"


def stored_order(folder: str) -> list[str]:
    """.bin files in the order they are stored in the folder (on FAT cards this is the directory order)."""
    try:
        return [e.path for e in os.scandir(folder)
                if e.is_file() and e.name.lower().endswith(".bin") and not e.name.startswith("._")]
    except OSError:
        return []


def order_consistent(files: list[CardFile]) -> bool:
    """True if the name order and the stored order of the fan videos agree (so the fan plays what the list shows)."""
    by_folder: dict[str, list[str]] = {}
    for f in files:
        if f.device:
            by_folder.setdefault(os.path.dirname(f.path), []).append(f.path)
    for folder, paths in by_folder.items():
        names = sorted(paths, key=lambda p: os.path.basename(p).lower())
        stored = [p for p in stored_order(folder) if p in set(paths)]
        if names != stored:
            return False
    return True


def numbered_name(index: int, path: str, width: int = 11) -> str:
    base = os.path.splitext(os.path.basename(path))[0]
    base = _NUM.sub("", base) or "video"
    return f"{index:02d}{base}"[:width]


def plan_order(paths: list[str]) -> list[tuple[str, str]]:
    """[(old path, new path)] for numbering the videos 01, 02, … in the given order (unique names)."""
    out, used = [], set()
    for i, p in enumerate(paths, 1):
        nm = numbered_name(i, p)
        cand, k = nm, 2
        while cand.lower() in used:
            cand = f"{nm[:9]}{k}"
            k += 1
        used.add(cand.lower())
        out.append((p, os.path.join(os.path.dirname(p), cand + ".bin")))
    return out


def apply_play_order(paths: list[str]) -> list[str]:
    """Put the videos in this play order: numbered names + stored order. Files are only moved on the card
    (never copied), so this is quick and safe; if anything fails, files are put back where they were."""
    plan = plan_order(paths)
    moved = []                          # (tmp path, original path, final path)
    tmp_dirs = []
    try:
        # 1) move every video aside (frees its place in the folder); a manifest remembers the names in case
        #    the card is pulled out half-way, so recover_reorder() can put everything back properly
        manifests: dict[str, list[str]] = {}
        for k, (old, new) in enumerate(plan):
            tdir = os.path.join(os.path.dirname(old), REORDER_TMP)
            manifests.setdefault(tdir, []).append(f"{k:04d}.bin\t{os.path.basename(old)}\t{os.path.basename(new)}")
        for tdir, lines in manifests.items():
            os.makedirs(tdir, exist_ok=True)
            tmp_dirs.append(tdir)
            with open(os.path.join(tdir, "names.txt"), "w", encoding="utf-8") as mf:
                mf.write("\n".join(lines))
        for k, (old, new) in enumerate(plan):
            tdir = os.path.join(os.path.dirname(old), REORDER_TMP)
            tmp = os.path.join(tdir, f"{k:04d}.bin")
            os.rename(old, tmp)
            moved.append((tmp, old, new))
        # 2) move them back one by one, in play order, with their new names
        done = []
        for tmp, old, new in moved:
            os.rename(tmp, new)
            done.append(new)
        return done
    except OSError:
        for tmp, old, new in moved:     # undo: every video goes back to its old name
            try:
                if os.path.exists(tmp) and not os.path.exists(old):
                    os.rename(tmp, old)
                elif os.path.exists(new) and not os.path.exists(old):
                    os.rename(new, old)
            except OSError:
                pass
        raise
    finally:
        for tdir in tmp_dirs:
            try:
                if not any(n.endswith(".bin") for n in os.listdir(tdir)):
                    os.remove(os.path.join(tdir, "names.txt"))
                    os.rmdir(tdir)
            except OSError:
                pass


def recover_reorder(root: str) -> int:
    """If a reorder was interrupted (card pulled out…), move parked videos back under their intended names.
    Returns how many were restored."""
    if not os.path.isdir(root):
        return 0
    n = 0
    folders = [root] + [e.path for e in os.scandir(root) if e.is_dir() and e.name != REORDER_TMP]
    for folder in folders:
        tdir = os.path.join(folder, REORDER_TMP)
        if not os.path.isdir(tdir):
            continue
        names = {}
        try:
            with open(os.path.join(tdir, "names.txt"), encoding="utf-8") as mf:
                for line in mf.read().splitlines():
                    parts = line.split("\t")
                    if len(parts) == 3:
                        names[parts[0]] = (parts[1], parts[2])
        except OSError:
            pass
        for e in sorted(os.scandir(tdir), key=lambda e: e.name):
            if not e.name.endswith(".bin"):
                continue
            old, new = names.get(e.name, (f"restored_{e.name}", f"restored_{e.name}"))
            dest = next((os.path.join(folder, c) for c in (new, old, f"restored_{e.name}")
                         if not os.path.exists(os.path.join(folder, c))), None)
            if dest:
                try:
                    os.rename(e.path, dest)
                    n += 1
                except OSError:
                    pass
        try:
            if not any(x.endswith(".bin") for x in os.listdir(tdir)):
                for x in os.listdir(tdir):
                    os.remove(os.path.join(tdir, x))
                os.rmdir(tdir)
        except OSError:
            pass
    return n


def next_number(files: list[CardFile]) -> int | None:
    """If the card's videos are numbered (01…, 02…), the number a new video should get so it plays last."""
    fan = [f for f in files if f.device]
    if not fan:
        return None
    nums = [int(f.name[:2]) for f in fan if _NUM.match(f.name)]
    if len(nums) < 0.7 * len(fan):
        return None
    return min(99, max(nums) + 1)


def eject(drive_root: str) -> bool:
    """Ask Windows to safely eject the card."""
    letter = drive_root[:2]
    ps = ("$s=(New-Object -comObject Shell.Application).Namespace(17).ParseName('%s');"
          "if($s){$s.InvokeVerb('Eject')}" % letter)
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], timeout=20,
                       creationflags=0x08000000, capture_output=True)
        return True
    except Exception:  # noqa: BLE001
        return False
