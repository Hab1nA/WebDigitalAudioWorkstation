# Transcription benchmark (synthetic ground truth)

Six 24 s synth tracks rendered with Serum 2 factory presets / the song-specific SFZ patch, with
known MIDI. See `docs/transcription-quality.md` for the questions, numbers and caveats.

```bash
# regenerate tracks (needs work/bench/states/*.state and work/serum_custom/ld_p1.state)
.venv/Scripts/python.exe experiments/transcription/generate.py
# recompute baseline vs cleaned vs melody metrics -> results.json
.venv/Scripts/python.exe experiments/transcription/evaluate.py
```

Metric definitions are in `metrics.py`; preprocessing is `src/drumscribe/transcribe/transcribe.py`.
