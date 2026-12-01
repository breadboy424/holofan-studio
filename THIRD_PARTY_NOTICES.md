# Third-party notices

HoloFan Studio's own code is MIT-licensed (see `LICENSE`). The Windows release bundles the components
below; their license texts are in `licenses/`.

| Component | Version | License | Use | License file |
|---|---|---|---|---|
| FFmpeg (BtbN/FFmpeg-Builds, `win64-lgpl`) | N-129410-g7deb6639f9 | LGPL-3.0-or-later | Decoding media, MP4 export (separate `ffmpeg.exe` process) | `FFmpeg_LICENSE.txt`, `LGPL-3.0.txt`, `GPL-3.0.txt` |
| Qt for Python (PySide6 / Shiboken6) and Qt 6 | 6.12.0 | LGPL-3.0 | GUI | `LGPL-3.0.txt`, `GPL-3.0.txt` |
| ONNX Runtime | 1.32.0 | MIT (+ notices) | Running the segmentation models | `onnxruntime_LICENSE.txt`, `onnxruntime_ThirdPartyNotices.txt` |
| U²-Net (`u2net_human_seg`, `u2netp`) | — | Apache-2.0 | AI segmentation models | `U-2-Net_LICENSE.txt` |
| rembg ONNX exports of U²-Net | v0.0.0 assets | MIT | Model files | `rembg_LICENSE.txt` |
| NumPy | 2.5.5 | BSD-3-Clause (+ bundled notices) | Image processing | `numpy_LICENSE.txt` |
| Pillow | 13.0.0 | MIT-CMU (HPND) | Image I/O | `Pillow_LICENSE.txt` |
| Python | 3.13 | PSF-2.0 | Runtime | `Python_LICENSE.txt` |
| PyInstaller bootloader | 6.22.3 | GPL-2.0 with bootloader exception | Executable launcher | `PyInstaller_COPYING.txt` |

## LGPL components

- **FFmpeg** is shipped unmodified as a separate executable (`ffmpeg/ffmpeg.exe`) and invoked as a subprocess.
  Source: <https://ffmpeg.org/download.html> (git revision `7deb6639f9`); build scripts:
  <https://github.com/BtbN/FFmpeg-Builds>. It can be replaced with any compatible `ffmpeg.exe`.
- **Qt / PySide6** are shipped unmodified as separate DLLs/modules in `_internal/`. Source:
  <https://download.qt.io/official_releases/QtForPython/> and <https://code.qt.io/>. They can be replaced with
  compatible builds of the same version.

## Trademarks and compatibility

5D Displayer is a product of its respective owner. HoloFan Studio is an independent project, not affiliated with
or endorsed by them. It contains no code from 5D Displayer; it writes files in the same `.bin` format for
interoperability with hologram fans.
