# AudioBoost

Normalize quiet video audio to a broadcast-standard loudness target without clipping or distortion. Accepts MP4, MOV, MKV, and WebM; always outputs MP4. Video is stream-copied when the codec is MP4-compatible, so quality is preserved and processing is fast.

Based on [Olanetsoft/audioboost](https://github.com/Olanetsoft/audioboost), adapted for Linux.

## How it works

Processing runs in two FFmpeg passes:

1. **Analysis pass** — measures the integrated loudness (LUFS), true peak, and loudness range of the audio.
2. **Encode pass** — applies a highpass filter at 80 Hz, gentle compression (−24 dB threshold, 3:1 ratio), then EBU R128 loudness normalization to the chosen target. Audio is re-encoded as AAC 192 kbps. Video is copied untouched if the codec is H.264, HEVC, AV1, or MPEG-4; otherwise it is re-encoded as H.264 (CRF 18, slow preset).

Output files are saved alongside the input as `<name>_boosted.mp4`.

## Requirements

- Python 3.11+
- FFmpeg (includes ffprobe)
- python3-tk (for the GUI)

```bash
sudo apt install ffmpeg python3.14-tk       # Debian / Ubuntu
sudo dnf install ffmpeg python3-tkinter     # Fedora / RHEL
sudo pacman -S ffmpeg tk                    # Arch
```

Optional — drag-and-drop support in the GUI:

```bash
pip install tkinterdnd2
```

## Running

```bash
./audioboost.sh
```

Or invoke Python directly:

```bash
python3 src/main.py
```

## GUI mode (default)

Launching with no arguments opens the graphical interface.

```bash
./audioboost.sh
./audioboost.sh /path/to/video.mp4    # pre-load a file on launch
```

**Interface:**

| Element | Description |
|---|---|
| Loudness target | Segmented control to pick a preset (YouTube / Podcast / Broadcast) |
| Drop zone | Click to open a file picker, or drag and drop one or more files (requires tkinterdnd2) |
| Queue list | Shows all queued files with status icons: ○ pending · ◐ processing · ✓ done · ✗ failed |
| Ready hint | Appears in accent colour once files are queued: "Ready — click Boost Audio to start" |
| Boost Audio | Starts processing the queue; pulses when files are ready to draw attention |
| Pass counter | Bold label shown during processing: "Pass 1 / 2 — Analyzing loudness" then "Pass 2 / 2 — Encoding" |
| Progress bar | Bounces (indeterminate) during the analysis pass; fills with a percentage during encoding |
| Cancel | Stops after the current file finishes its active FFmpeg pass |
| Show in Files | Opens the output directory in your file manager (xdg-open) |
| Process another | Clears the queue so you can start a new batch |

Multiple files can be queued at once. Failed files show an error dialog with the last 20 lines of FFmpeg output.

## CLI mode

Pass `--cli` to process files headlessly with no GUI.

```bash
./audioboost.sh --cli [--target TARGET] FILE [FILE ...]
```

### Options

| Option | Values | Default | Description |
|---|---|---|---|
| `--cli` | — | — | Run headless; no GUI window is opened |
| `--target` | `youtube`, `podcast`, `broadcast` | `youtube` | Loudness normalization preset |
| `FILE ...` | one or more paths | — | Video files to process (in GUI mode, the first file is pre-loaded) |

### Loudness presets

| Preset | Integrated | True Peak | LRA | Typical use |
|---|---|---|---|---|
| `youtube` | −14 LUFS | −1.5 dBTP | 11 LU | YouTube, general online video |
| `podcast` | −16 LUFS | −1.5 dBTP | 11 LU | Podcasts, spoken-word audio |
| `broadcast` | −23 LUFS | −1.0 dBTP | 20 LU | EBU R128 broadcast standard |

### CLI examples

```bash
# Normalize a single file to the YouTube preset (default)
./audioboost.sh --cli video.mp4

# Normalize to the podcast preset
./audioboost.sh --cli --target podcast interview.mp4

# Batch-process several files to broadcast standard
./audioboost.sh --cli --target broadcast ep1.mkv ep2.mkv ep3.mov
```

Progress is printed to stdout in 10 % increments:

```
  video.mp4: Analyzing loudness… 0%
  video.mp4: Analyzing loudness… 10%
  ...
  video.mp4: Processing audio… 80%
  ✓ video_boosted.mp4
```

Errors are printed to stderr. Exit code is `0` on full success, `1` if any file failed, `2` if no files were given.

## Supported input formats

| Extension | Container |
|---|---|
| `.mp4` | MPEG-4 |
| `.mov` | QuickTime |
| `.m4v` | iTunes Video |
| `.mkv` | Matroska |
| `.webm` | WebM |

Output is always `.mp4` (MPEG-4 container, AAC audio).

## Output location

Output files are written to the **same directory as the input file**, named `<original>_boosted.mp4`. If that file already exists, a numeric suffix is added: `<original>_boosted_2.mp4`, `_boosted_3.mp4`, and so on.
