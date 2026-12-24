# Tiro

Local GPU speech recognition, speaker-aware AI subtitle translation, and LaMa watermark removal for Windows.

Tiro transcribes a video's soundtrack locally on your NVIDIA GPU, separates speaking voices so every speaker change starts a new subtitle line, translates the transcript using the AI provider and API key you choose, optionally removes fixed or moving watermarks with LaMa inpainting, and writes `<video>.tiro.mkv` alongside your untouched original file.

## Highlights

- **Local GPU transcription & speaker separation**: Whole-audio `faster-whisper` (`large-v3-turbo`) paired with `sherpa-onnx` (`pyannote` segmentation-3.0 + NVIDIA NeMo `TitaNet-Small` speaker embeddings) cuts cues cleanly at clause boundaries and voice changes.
- **Document-aware LLM translation**: Builds a document summary and glossary from the full transcript first, then translates in overlapping chunks with resilient outage backoff (`Anthropic`, `OpenAI`, `Google Gemini`, `DeepSeek`, or any `OpenAI-compatible` endpoint). Only transcript text is sent to your chosen provider—never video or audio.
- **Display-relative ASS subtitles & lossless stream muxing**: Auto-sizes ASS typography to 5% of each video's shorter display edge (accounting for SAR and rotation) and muxes multiple subtitle tracks into MKV without re-encoding video or audio when watermark removal is off.
- **GPU watermark detection & LaMa removal**: Detects persistent and moving overlays by edge persistence and gradient coherence, lets you inspect/adjust boxes or run a 5-second preview in the timeline editor, and inpaints with ONNX Runtime CUDA + `big-lama`.
- **Zero telemetry, local DPAPI key storage**: No API keys ship with Tiro. On first launch you pick a provider and paste your own API key; Tiro verifies it with a minimal test request and encrypts it locally with Windows DPAPI (`provider.json` under `TIRO_HOME` or `app\data`, git-ignored).
- **English by default**: Interface language defaults to English (`简体中文` toggle available in Settings), and fresh installations select `Original` + `English` subtitle tracks by default.

## Repository Layout

```text
src/subs/tiro_subs/
  asr.py             # Whole-audio faster-whisper transcription & voice-onset word timing
  diarize.py         # Speaker segmentation & bounded speaker clustering (sherpa-onnx)
  translate.py       # Two-pass glossary + overlapping-chunk LLM subtitle translation
  providers.py       # Stdlib HTTP clients, 30-min outage budget, key redaction & Windows DPAPI storage
  ass.py             # Display-geometry-aware ASS subtitle renderer
  wm_detect.py       # Fixed & moving watermark detection across sampled frames
  wm_engine.py       # Tiled LaMa ONNX GPU inpainting pipeline
  wm.py              # Watermark worker & post-run residual check
  webui.py / web/    # Edge WebView2 desktop UI (HTML/CSS/JS)
  gui.py             # Controller logic & Tkinter fallback UI
  supervision.py     # Windows Job Object process supervision, GPU mutex & stall detection
  cli.py / worker.py # CLI entry point & structured JSON batch worker
share/
  build_share.ps1        # Assembles a standalone portable Windows folder (Tiro.exe)
  prepare_wm_runtime.ps1 # Installs isolated CUDA ONNX Runtime & LaMa model for watermark removal
  lang/                  # UI localization tables (en.txt, zh-Hans.txt)
  THIRD_PARTY.txt        # Third-party software and model attributions
tools/
  export_lama_onnx.py    # Exports TorchScript big-lama.pt to opset-17 MatMul-DFT ONNX
  make_icon.py           # Generates src/tiro.ico and src/tiro.png
tests/                   # Offline unit, supervision, ASS muxing, and retry regression suites
```

## Requirements

- **OS**: Windows 10 or 11 (64-bit)
- **GPU**: NVIDIA GPU with current CUDA 12 drivers (~6 GB VRAM recommended)
- **Python**: Python 3.12+
- **FFmpeg**: `ffmpeg` and `ffprobe` on `PATH` (or placed at `src/ffmpeg.exe` / `app/ffmpeg.exe` in a portable build)

## Running from Source

1. Install Python dependencies and FFmpeg:
   ```powershell
   pip install -e ".[dev]"
   ```
2. Place the local speech and diarization models under `models/` at the repository root:
   - `models/whisper-large-v3-turbo/` ([faster-whisper-large-v3-turbo](https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo))
   - `models/diarization/segmentation-pyannote-3.0/model.onnx` and `models/diarization/embedding-titanet-small/model.onnx` ([sherpa-onnx speaker models](https://github.com/k2-fsa/sherpa-onnx))
   - *(Optional, for watermark removal)* `models/lama/lama_mmdft2_op17.onnx` exported via `python tools/export_lama_onnx.py`
3. Launch the desktop window:
   ```powershell
   python -m tiro_subs.webui
   ```
   Or run the CLI directly:
   ```powershell
   python -m tiro_subs video.mp4 --target en
   ```

By default, user settings, encrypted API credentials, transcripts cache, and logs are stored in `TIRO_HOME` (or `src/data` / `app/data`), which is excluded from version control.

## Building a Portable Windows Folder

`share/build_share.ps1` and `share/prepare_wm_runtime.ps1` assemble a self-contained portable folder using the official signed embeddable CPython `pythonw.exe` launcher (`Tiro.exe`) and strip any `settings.json`, `provider.json`, `cache`, or `logs` from the output directory:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File share\prepare_wm_runtime.ps1 -Out D:\Tiro_dist -Lama path\to\lama_mmdft2_op17.onnx
powershell -NoProfile -ExecutionPolicy Bypass -File share\build_share.ps1 -Out D:\Tiro_dist -Ffmpeg path\to\ffmpeg.exe
```

## Running Tests

All test suites run offline without live API keys or network requests:

```powershell
pytest -q tests
```

## License

Tiro's source code is released under the [MIT License](LICENSE). Third-party components and models used in portable builds remain under their respective upstream licenses—see [THIRD_PARTY.txt](THIRD_PARTY.txt).
