# Stage 2 experiments (timbre)

Diagnostic scripts, run from the repo root with `.venv/bin/python experiments/stage2/<script>.py`.
They assume `work/<song>/` holds the BS-RoFormer drum stem, its ADTOF transcription and, for
the sub-stem scripts, `drumsep/` (6 stems from `drumsep.py`).

| script | question |
|---|---|
| `purity.py` | do per-song clusters of drum-stem features match reference fine labels? |
| `drumsep.py` | split the drum stem into kick/snare/toms/hh/ride/crash (MDX23C-DrumSep) |
| `substem_diag.py` | which sub-stem carries each reference label; hh decay open vs closed; tom pitch ranking |
| `substem_auto.py` | unsupervised per-song version (normalized energies + GMM open/closed) |
| `hh_decay.py` | decay measurement variants for open/closed |
| `purity2.py` | cluster purity with sub-stem features |
| `loso.py` | leave-one-song-out supervised classifier on the user's transcriptions |

Results are summarized in `docs/stage2-timbre.md`.
