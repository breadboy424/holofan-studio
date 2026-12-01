# HoloFan Studio

**An open-source alternative to 5D Displayer** for POV hologram LED fans.

Editor and encoder that produces `.bin` files in the 5D Displayer format, bit-exact with 5D Displayer's own
encoder for all 11 device types (F-Mini11/18/20, F1–F5, F-360A/B/C). Adds a timeline editor, GIF/video/URL
import, chroma key and AI segmentation, an effects library, and an SD card manager.
Portable Windows app: unzip, run, no install.

![Main window](docs/screenshots/main.png)

## Download

Get the latest `HoloFan-Studio-*-win64.zip` from **[Releases](../../releases/latest)**, extract it, and run
`HoloFan Studio.exe`. The executable is not code-signed, so SmartScreen may show a warning:
**More info → Run anyway**.

## Features

**Encoding**
- 5D Displayer `.bin` output for every device type; byte-identical to 5D Displayer's encoder (verified against
  its `Bin` class for all 11 types, headers included)
- 4× supersampled polar sampling (or 5D Displayer's nearest-pixel sampling), 5D Displayer gamma LUT, global gain
- 20 fps, 32 kHz 8-bit audio track; single-frame output for still images
- Timeline → single `.bin`, one `.bin` per clip, or `.mp4` (clean or LED-simulated)

**Input**
- Images, GIF / animated WebP / APNG, any video ffmpeg decodes, existing `.bin` files
- Paste (Ctrl+V) files, images, or URLs (Giphy/Tenor links resolved); drag and drop
- Animated GIFs resampled to 20 fps from their frame delays; alpha composited onto #000000

**Editing**
- Timeline with cut / crossfade / dip-to-black transitions, fades, drag-reorder, undo/redo
- Per clip: trim, speed 0.1–8×, reverse, ping-pong, loop count; brightness, contrast, saturation, hue,
  black cutoff; fit / fit-to-circle / cover / stretch, zoom, pan, rotation, continuous spin, flips; volume
- **Chroma key**: auto-detects solid backgrounds on import and keys them to black
- **AI segmentation**: per-frame U²-Net (person / object models), CPU via ONNX Runtime, fully offline;
  masks cached per source
- Live LED simulation of the selected device
- Procedural effects library (neon text, globe, cube, galaxy, helix, rings, equalizer, heartbeat, plasma,
  warp) with seamless loops

**SD card**
- Detects removable drives; lists `.bin` files with device type, length, size, thumbnails
- Preview playback straight from the card; rename, delete, copy to/from PC, import into the timeline
- Play-order editing: renames with `NN` prefixes and rewrites FAT directory order (move-only, rollback on
  failure, recovery after interruption)
- Batch encode directly to the card; next-number naming; card device-type detection

**General**
- Autosave + crash recovery, recent projects, look copy/paste and default look, preferences, test patterns
  per device type

<p>
  <img src="docs/screenshots/effects.png" width="49%">
  <img src="docs/screenshots/sd_manager.png" width="49%">
</p>

## Devices

| Device | LEDs / arm | Spokes | Depth | Geometry | Type byte |
|---|---|---|---|---|---|
| F-Mini11 | 48 | 300 | 5-bit | round | `7` |
| F-Mini18 | 80 | 360 | 5-bit | round | `4` |
| F-Mini20 | 96 | 360 | 5-bit | round | `9` |
| F1 | 116 | 520 | 6-bit | round | `1` |
| F2 | 144 | 520 | 6-bit | round | `2` |
| F3 | 200 | 520 | 6-bit | round | `3` |
| F4 | 171 | 450 | 6-bit | round | `1` (10) |
| F5 | 133 | 520 | 6-bit | round | `1` (11) |
| F-360A | 80 | 520 | 6-bit | cylinder | `5` |
| F-360B | 144 | 520 | 6-bit | cylinder | `6` |
| F-360C | 200 | 520 | 6-bit | cylinder | `8` |

## File format

```
header   (OFFSET[b1^b2^b3] + 1) * 4 bytes: 0xEE, ASCII type digit, 2 random bytes, XOR chain over OFFSET table
frame    spokes × ceil(LEDs·3/8) × bits bytes  — per spoke: bit planes MSB-first, LEDs outer→inner, B G R bits
         + 1600 bytes audio (unsigned 8-bit PCM, 32 kHz mono → 20 fps)
trailer  100000 zero bytes
```
Spokes run counter-clockwise from 3 o'clock; colours pass through a 256-entry gamma LUT. See
[`src/holofan/fanformat.py`](src/holofan/fanformat.py).

## Building from source

Python 3.13, Windows.

```
pip install -r requirements.txt
python tools/fetch_deps.py      # LGPL ffmpeg + U²-Net ONNX models (not stored in git)
python src/holofan_main.py      # run from source
python build.py                 # portable build → dist/HoloFan Studio/
```

## License

MIT (see [`LICENSE`](LICENSE)). Bundled third-party components (FFmpeg LGPL build, Qt/PySide6, ONNX Runtime,
U²-Net models, NumPy, Pillow, Python) are listed with their licenses in
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) and [`licenses/`](licenses/).

Not affiliated with or endorsed by the makers of 5D Displayer. No 5D Displayer code is included; the `.bin`
format is implemented for interoperability.
