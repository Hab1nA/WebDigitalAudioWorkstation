# Stage 1 remediation round — 2026-12-16 (user-required, thorough)

User feedback: the previous round did not fully follow the goal instructions; Stage 2 is blocked
until the user is satisfied. This document anchors the plan up front and records the history.

## Requirements restated (from the goal message)

- R1. Act on the self-reflection; finish everything thoroughly, no shortcuts.
- R2. No expansion of transcription instrument coverage and **do not start Stage 2**.
- R3. Architecture bug fixes / complete Stage 1 leftovers.
- R4. New accuracy-measurement methods beyond pitch/timing; drum and bass timbre must be matched
  against the original song.
- R5. Scores must be more reasonable/standard/readable.
- R6. General system: one audio file in → whole pipeline out; not fitted to current songs.
- R7. Introduce more songs from the user's music directory only for sample review, and inspect every
  generated project one by one for transcription inaccuracies or other problems.
- R8. Actively keep plan/history docs, actively invoke skills, actively dispatch subagents.
- R9. Ask the user proactively when uncertain; report progress proactively.
- R10. Computer-use Cubase import verification if possible.

## Deliverables / completion checklist

- [ ] D1. Plan anchored in this doc before work; todo list live; progress reported.
- [ ] D2. Independent adversarial-reviewer audit of the latest round changes
      (`notation.py`, `drum_kit.py`, `rebuild_drum_kits.py`, `eval_timbre.py`, `rebuild_scores.py`,
      `pipeline.py`, docs claims) → every finding fixed or explicitly justified with tests.
- [ ] D3. Per-song audit of every generated output (7 main + single_file + 3 extra): one table per
      song covering timing/tempo, drum fidelity/kit coverage, bass reference/coverage/fidelity,
      vocal checks, chord checks, score/pdf checks, timbre match, anomalies found; follow up
      concrete problems (especially sunfaded drum-kit negative gain and the 4 Chinese songs without
      reference scores).
- [ ] D4. Fresh end-to-end generality run of the current code on at least one NEW song from
      `library/` (not one of the previous 10) via single audio file (auto MVSEP separation, default
      pipeline, GAME) + full verify + timbre eval; inspect its output for issues.
- [ ] D5. Genuine bass-timbre improvement: evaluate beyond the 5 GM programs or fix the
      selection/render so the chosen bass timbre demonstrably matches the original stem better
      (with a quantitative before/after and artifacts updated if selected timbre changes);
      never use a synth bass for a real-bass slot (user rule).
- [ ] D6. Drum timbre: investigate sunfaded negative kit-match and fix/justify; keep relative-level
      fix.
- [ ] D7. Re-run full gates: `scripts/check.sh` (ruff + Python + frontend), verify on all outputs
      and variants, timbre eval logs, docs/memory/checklist updated.
- [ ] D8. Cubase computer-use verification attempted again; if still blocked by controller busy,
      ask the user and document the blocker honestly.
- [ ] D9. Skills invoked (computer-use, verification-before-completion/systematic-debugging etc.),
      subagents dispatched (adversarial reviewer + independent per-song audit/research).

## Action log

- 00:00 Plan anchored in this file; todos updated; starting parallel subagent audits.
- 00:05 Dispatched 3 parallel subagents (read-only): adversarial-reviewer on latest code/docs,
  general-purpose independent per-song audit of all 10 outputs, research-scout on bass timbre
  improvement options (song-specific bass sampling vs extra soundfonts/GM selection).
- 00:08 Loaded systematic-debugging skill. Started fresh single-file end-to-end run on a NEW song:
  `C:/Users/XKZ/Music/output/深淵/0 original.flac` -> `work/stage1_new/shenyuan` (default pipeline,
  auto MVSEP separation + GAME), log `work/stage1_new/shenyuan_run.log`.
- 00:10 Computer Use: getState recovered; attempted getApp("Cubase 15") — it launched Cubase15.exe
  (pid 4197240) but the helper returned response-lost/CONTROLLER_BUSY; will retry observation after
  startup.
- 00:12 Loaded `superpowers:verification-before-completion` skill (in addition to systematic-debugging).
- 00:15 Computer Use Cubase verification SUCCEEDED (after retrying via active window binding):
  - Launched Cubase 15 (pid 2936), created blank project via Hub click (event strategy needed).
  - File > 导入 > DAWproject... → accepted "创建新工程?" via `performSecondaryAction(AXPress)` →
    chose folder `C:/Users/XKZ/Documents/Cubase Projects/drumscribe_verify_import` → selected
    `work/stage1/single_file_test/Song.dawproject` → Cubase created "无标题2" and imported it.
  - Screenshot evidence: Mix/Lead Vocal/Back Vocal/Drums/Bass/Guitar/Piano/Other audio tracks,
    4 preview tracks, and 4 MIDI note tracks visible; clips/notes start at project bar 5; time
    signature 4/4. Cubase extracted `Preset/serum_{bass,chords,drums,vocal}.vstpreset` and audio
    files into the import folder (mix.wav etc. 9.26 MB; a 0-byte `Mix (reference)_01.wav` sidecar
    appeared alongside the valid mix.wav — worth noting).
  - Limitation: physical clicks on the project window are refused (`independent_surface_requires_association`),
    so further in-UI checks (e.g. opening the Serum editor or playing the transport) still need
    user confirmation; `performSecondaryAction(AXPress)` works on dialog buttons/menus only.
- 00:25 D5 bass-timbre prototype (before changing any core file): extracted one real bass sample per
  pitch from `audio/bass.wav` using quantized raw start/end, placed them at note onsets and compared
  log-mel shape with the original bass stem (`eval_timbre._compare_arrays`, RMS-normalized):
  11 songs bass-sample resynthesis **.854–.995** (mean .960) vs GM preview **.751–.969** (mean .876),
  +.083 mean; e.g. Star-mine .988 vs .917, GO .991 vs .885, 天海初会 .967 vs .768. Created
  `src/drumscribe/stage1/bass_kit.py` + `BassKitTest`; wired `serum_patch.build_role_patch` to accept
  bass song samples and `pipeline.py` to extract them (rebuild script prepared).
- 00:30 Independent per-song audit (general-purpose agent, read-only) and adversarial code review
  returned. Key real defects found (must fix, not just report):
  - [P1/A2] drum kit common-gain selected near-silent hits from arbitrarily-scaled DrumSep substems:
    Star-mine ride peak .004, ittai hh_closed .019, etc. (audible missing drums in Serum patch).
  - [A1] bass fill-dominated in 叁日蝴蝶 (75.8% notes / 74.3% beats), 天海初会 (72.8/80.7),
    航行日记 (67.9/69.2), single_file_test (85.5/91.7); audit active_audio_covered is circular;
    no reference accuracy check for the 4 Chinese songs.
  - [A3/P2] eval_timbre drum metric compares different frame masks (sunfaded GM only on 922 vs kit
    2446 frames), omits GM fallback samples, raw hit times vs preview quantized times; sunfaded
    negative gain is mostly metric artifact (same 922 frames .808 vs .830; all 2500 .753 vs .649)
    plus genuine snare-heavy balance (51% snare energy). Similarly bass kit metric raw vs quantized.
  - [A4] scores over-fragmented into 64th-triplet ties: nee bass 2046 64ths, sunfaded 1830; root
    cause absolute 1/24 snapping after fractional project shift + splitting sustained notes at
    harmony/mark ticks.
  - [A5] drum fine labels: ittai reference cymbals 218 vs output 51 (hihat 658 vs 504) —
    ADTOF coarse-family restriction prevents rescue; tom_mid GM 45 (ref) vs 47; sunfaded many
    low-confidence fine labels (median .634).
  - [A6] drum same-slot collisions drop 1 hit in 航行日记 and nee; bass quantization drops 1-12
    raw notes per song silently; need preserve/split or surface counts.
  - [A7] vocal low end-of-track artifacts: 邂逅 G1 24.25 beats to end, 航行日记 G1 17.75 beats,
    itsudatte 32 31.75 beats; pitch <43 ghosts.
  - [A8] SFZ `sample=` paths with spaces are unquoted (invalid for standard SFZ parsers) in all
    patches and embedded SFZ — must quote and rebuild all patches/states.
  - [A9] chord score binary-snapped (harmony shifts up to .056 beat) vs 1/12 chart; report lacks
    score_grid lines for chords/drums; try adaptive chord score now that tuplet crash fixed.
  - [A10] existing outputs missing run_options.json (11/11) and start_bar in tempo.json (10/11);
    first note 15.992/15.993 beat (< bar-5 line 16) in 天海初会 / single_file_test.
  - [Review P2] notation polyphonic groups extend short chord notes to longest duration; pre-score
    clipped note gets orphan tie_stop; MusicXML child order not DTD order (time-modification before
    type, tie after type/dot); rebuild_scores loses key without old XML and leaves stale score_grid
    on cleanup; rebuild_drum_kits silently falls back without substems and doesn't validate frames.
  - [Review P3] docs miscounts (9/11 positive not 8/11; 11 outputs not 10; RMS-normalized bass probe
    margins shrink not grow; chosen_is_best is tautological); tests self-referential.
- 00:32 Fresh e2e on new song `深淵` (single file, auto MVSEP + all default stages) finished and
  passed verify (`work/stage1_new/shenyuan`, 263.4 MB, 1215 drum hits, 533 bass, 503 vocal, 171
  chords; kit match .972 vs GM .796). This run used pre-bass-kit pipeline code; re-run after fixes.
- 00:45–02:15 Root-cause fixes implemented after both audit reports:
  - **Alignment root cause (phase=0 songs)**: `pickup = max(0, p-beat0)` collapsed to 0 when audio
    starts slightly AFTER the first bar line (beat0 > p, phase=0 songs: 叁日蝴蝶/天海初会/航行日记/
    single_file_test/sunfaded/nee). Shift became fractional (`beat0-16`), so every bar line sat
    ~10-20 ms before project bars; e.g. 天海初会 first note project beat 15.992 (<bar5) and all note
    starts were ~15-20 ticks off beat grid, causing score fragmentation. Fixed to
    `pickup=(p-beat0)%bpb` in pipeline/rebuild_scores/verify_stage1/rebuild_chord_score/
    build_synth_project → shift is now integer `-16` for these songs, song bar lines align exactly
    with project bars, audio enters inside bar 5, notes on the adaptive grid stay clean. Probe:
    nee bass 64th-triplets dropped 2046→72, vocal 1537→0, chords 1907→3; Star-mine unaffected.
  - **Notation**: `_note`/`_rest` child order fixed to MusicXML 3.1 DTD (duration, tie, voice, type,
    dot, time-modification, staff, notations); notes before project start are clamped with no orphan
    tie-stop; harmony/rehearsal marks inside sustained notes/rests now use MusicXML `<offset>`
    instead of cutting notes (verified MuseScore honor offsets in an mxl roundtrip; PDFs render);
    polyphonic chords with unequal note durations now emit tied chord segments instead of extending
    shorter notes; chords score switched from binary 1/8 to adaptive via `_write_score` (probe
    renders on nee/Star with MuseScore 4; report score_grid now includes chords).
  - **Bass timbre**: `bass_kit.extract_bass_kit` now picks a representative note by 16-harmonic
    profile median (prefers detector notes conf≥.5 over fill; min duration 0.12 s; rejects
    octave-mislabel candidates with no odd harmonics); pipeline extracts real bass-stem one-shots
    into Serum bass patch (GM fallback for missing pitches); rebuild script ready. Prototype match
    improved ittai from .800 (longest-note pick) to .988; 11-song mean .960 vs preview .876.
  - **Drum kit**: `extract_drum_kit` now calibrates DrumSep substems to the full drum-stem scale
    (`<full,sub>/<sub,sub>`), rejects quiet bleed hits (source peak ≥35% of key max, median-based
    candidate ranking), and drops any sample >26 dB below the kit's loudest piece so GM fallback
    covers it; new tests for quiet outlier + substem calibration.
  - **Drum collisions**: `parts/drums/quantize.py` detects same-key same-slot collisions with
    distinct onset times and uses subdiv 6/8 when it separates them; records
    resolved_collisions/dropped_hits (航行日记 & nee 1 collision each resolved, 0 dropped).
  - **Drum fine labels**: hihat-labeled hits with fine-model cross-family probability ≥0.5 and
    cymbal substem energy >1.2× hh substem are rescued to crash/ride (ittai crash+ride 51→~109 vs
    library ref 218; Star/GO unaffected/3 rescues). tom_mid GM mapping kept at 47 (documented).
  - **Vocal**: `filter_vocal_range` drops out-of-range low artifacts (MIDI<36 G1/Ab1 end-of-track
    notes); report `dropped_low_artifacts` + `raw_dropped`.
  - **SFZ**: sample paths quoted (`sample="..."`) so paths with spaces parse in standard SFZ
    loaders; SerumPatchTest asserts quoting.
  - **Bass/audit transparency**: PitchNote carries `source` (`fill` vs detector) preserved through
    transform/quantize; audit reports fill_note_fraction/fill_beat_fraction and Basic Pitch pitch
    support for fill notes, and flags drums dropped collisions; report includes raw_quantized_notes/
    raw_dropped; pipeline writes `analysis/key.json`; rebuild_scores reads key.json/report before old
    XML and removes stale score_grid lines when a part is cleaned.
  - **eval_timbre.py** rewritten to compare kit resynthesis vs GM preview on the SAME frame mask
    using actual project MIDI notes (quantized times, velocities, note durations), manifest samples
    including GM fallback zones and SFZ loop regions; added all-active-frame context values.
  - **rebuild_drum_kits.py** hardened: extract to temp, refuse if substems missing when report says
    substem sources, compare frame counts, rebuild drum patch + embedded state on mismatch with
    rollback on failure.
  - **Python bug**: `pitch._pyin` fallback raised TypeError (`float(list)`); fixed to mean
    confidence.
  - Test pipeline regression on `work/stage1_test_new/single`: verify ALL CHECKS PASSED after fixing
    verify SFZ quoted-path parsing; eval_timbre kit metrics: bass kit_match .945 vs preview .767
    (+.178, 104/110 notes from real bass samples), drums kit .904 vs GM .865 (+.039) on shared
    frames; SFZ samples quoted; bass_kit_p027 + GM fallback p028 in manifest; all three pitched
    scores adaptive with harmony `<offset>`.
  - Full regeneration of all 11 outputs started in parallel; first batch (Star-mine, GO-MY-WAY,
    ittai, 邂逅) + second batch Chinese songs (叁日蝴蝶, 天海初会, 航行日记) + single_file_test done
    and verified (`ALL CHECKS PASSED`). Key results so far:
    * bass real-sample kit match vs GM preview: Star .990 vs .916, GO?, ittai .988 vs .834,
      邂逅 .995 vs .969, 叁日 .948 vs .862, 天海 .914 vs .781, 航行 .898 vs .885, single .945 vs
      .767 (all positive).
    * drums kit vs GM shared-frame match: Star .946 vs .890 (+.056), ittai .928 vs .930 (-.002),
      邂逅 .913 vs .854 (+.059), 叁日 .893 vs .927 (-.034), 天海 .930 vs .887 (+.043),
      航行 .880 vs .875 (+.005), single .904 vs .865 (+.039).
    * 航行日记 1266 hits → 1266 notes (collision resolved, dropped 0); 天海/叁日/航行 bass fill
      warnings now surfaced in report (`fill_note_fraction .68-.76`); 邂逅 dropped 1 G1 vocal
      artifact; 64th-triplet counts dropped massively on nee/sunfaded/single after shift fix.
  - Also fixed stale `drums_kit_p*.wav`/`bass_kit_p*.wav` cleanup after successful extraction in
    pipeline (first regenerated songs cleaned manually afterwards).
  - Bass fill investigation (A1): tried (a) using Basic Pitch note pitches to guide every fill group,
    (b) harmonic-comb pitch search over 24–55 for fill notes, (c) `pyin` fallback, (d) octave-up
    resampling before SwiftF0, (e) applying `_harmonic_pitch` to raw SwiftF0 notes. On the 6 songs
    with reference bass, current old fill F1 .741/.747/.728/.707/.810/.755 vs raw-only
    .738/.745/.751/.749/.830/.735; BP-guided fill .733/.719/.714/.707/.815/.741; comb pitch
    .738/.718/.712; octave-up SwiftF0 notes 19 vs 25 on excerpt; raw pitch rewrite hurt all 6
    slightly. Reason: these four Chinese bass stems have weak/noisy fundamentals (SwiftF0 frame conf
    median .07–.36; FFT shows octave/harmonic ambiguity) so no tested alternative improved reference
    accuracy; kept old fill algorithm instead of guessing, added transparent audit metric
    (`fill_note_fraction`, `fill_beat_fraction`, `fill_bp_pitch_support`, report/audit warning) and
    documented the limitation for the 4 songs without reference scores. Raw detector→quantized drops
    are now counted/reported (`raw_quantized_notes`/`raw_dropped`, pipeline warning).


## Final results (17:00)

- Regenerated all 11 outputs (7 main + single_file_test + 3 extra) with current code: all verify
  `ALL CHECKS PASSED` (`work/stage1/final_verify.log`, `work/stage1_extra/extra_verify.log`).
- New song `深淵` from single `0 original.flac` regenerated with current code and verify passed
  (`work/stage1_new/shenyuan_verify.log`); `--start-bar 3`, `--start-bar 1`, `--no-pdf` variants
  regenerated and verified (`work/stage1_startbar3_verify.log`, `work/stage1_startbar1_verify.log`,
  `work/stage1_nopdf_verify.log` all `ALL CHECKS PASSED`).
- `eval_timbre.py` final (same-frame, MIDI-driven, manifest+loops):
  - bass kit vs GM preview: 11/11 positive, mean **.966 vs .881 (+.085)**, range .898–.995,
    note coverage 94.5–100% (fallback 0–10 notes).
  - drums kit vs GM preview shared frames: **.909 vs .887 (+.022)**, 8/11 positive; all active
    frames **.905 vs .860 (+.046)**, 9/11 positive; coverage 100%, kit share 98.1–100%.
  - sunfaded: bass .984 vs .968 (+.016); drums shared .817 vs .832 (-.015), all frames .799 vs
    .656 (+.143); `深淵`: bass .953 vs .877 (+.076), drums .886 vs .816 (shared +.070), all .973
    vs .810.
- `summarize_outputs.py` wrote `work/stage1/PER_SONG_AUDIT.md` (11 outputs + 深淵).
- `scripts/check.sh`: ruff clean, **274 Python tests OK**, 29 frontend tests OK
  (`work/stage1/final_check.log`).
- Computer Use: successfully imported `work/stage1/single_file_test/Song.dawproject` into
  Cubase 15 verification project (tracks/MIDI/bar5/Serum presets evidence), physical project
  window clicks blocked; user audition pending.
- Not started: Stage 2 (per user instruction).


## Follow-up: 叁日蝴蝶 bar 17 漏检底鼓 (18:30)

User reported two kicks audible in the original at project bar 17 beats 3–4 but missing from both the
drum MIDI track and drum preview.

- Diagnosis: project bar 17 beat 3 = raw beat 50 = 19.999 s, beat 4 = raw beat 51 = 20.399 s
  (150 BPM, phase 0, `shift = -16`). The drum stem has clear kick transients at 20.20 s and 20.41 s
  (low-band 30–120 Hz onset peaks stronger than neighbouring detected kicks at 19.4/19.6 s; spectral
  centroid only 59–62 Hz vs 93–101 Hz — deep sub-only kicks with little beater click). ADTOF raw
  activations at 20.19/20.39 are 0.279/0.216; after the stock peak-picker moving-average subtraction
  those become 0.217/0.173, below the stock kick threshold 0.22 (the second is also below raw 0.22).
  `drums_raw.json` had no hits there, so quantization/labelling/export/preview were not at fault.
- Fix (`parts/drums/transcribe.py`): kick-only threshold scale `KICK_THRESHOLD_SCALE = 0.5`
  (threshold 0.11 vs stock 0.22); other classes keep stock thresholds. On 4 reference-score songs,
  mean coarse drum F1 changed .6401→.6414 (kick recall up, precision nearly unchanged); synthetic GM
  drum benchmark unchanged (macro F1 .987, same 89 hits). Regression test
  `DrumKickThresholdTest` checks a weak kick activation 0.15 is caught while a 0.15 hihat is not.
- Regenerated and verified all outputs (11 main/extra + `深淵` + 3 variants): every verify log
  `ALL CHECKS PASSED` (`final_verify.log`, `extra_verify.log`, `shenyuan_verify.log`,
  `startbar3/1`/`nopdf_verify.log`).
  `叁日蝴蝶` raw hits 1506→1525; `drums_raw.json`, `midi/drums.mid`, and the `Drums` lane in
  `Song.dawproject` all contain kick notes at project beats 66.5 (bar 17 beat 3.5, vel .45) and
  67.0 (beat 4, vel .39); `drums_preview.wav` has low-band transients at 20.23/20.43 s; tempo stays
  150 BPM constant phase 0. New `PER_SONG_AUDIT.md` has 12 songs.
- After regeneration: bass kit vs preview 11/11 positive mean .966 vs .881 (+.085); drums shared
  frame 8/11 mean .909 vs .887 (+.022), all-frame .906 vs .861 (9/11); `深淵` bass .953 vs .877,
  drums shared .887 vs .819, all .973 vs .811.
- `scripts/check.sh`: ruff clean, **275 Python tests**, 29 frontend tests OK
  (`work/stage1/final_check.log`).


## Follow-up: crash/ride labels and dense crash (2026-12-16 evening)

User reported `叁日蝴蝶` has many crash hits labelled ride and dense crash where the original is
sparse.

- Diagnosis: `cymbal_features` used absolute post-onset substem levels normalised by each stem's own
  p90, with no pre-onset baseline. A crash's 2-3 s decay keeps the crash substem level near p90, so
  successive ride/hi-hat hits during the ring are classified as new crashes; a quiet/unused stem's
  own p90 (bleed) also makes bleed look like ride evidence. In `叁日蝴蝶` 200-220 s the old model
  gave 57 crash labels among 74 cymbal hits. While verifying alignment, the old ±1 s
  cymbal-only reference offset search was found to misalign `いつだって僕らは` by two bars
  (+0.53 s instead of −2.12 s) and `ittai` slightly (+0.35 instead of +0.27 s); all evaluation now
  aligns with all drum classes in ±5 s.
- Fix: new `crash_ride_features` (substem←full-stem least-squares gain calibration, single common
  p90 reference, onset-rise pre-baseline subtraction `E - max(0, E - R + 16)`, plus force-crash
  for strong new crash attacks `R_crash>=3 dB & EB_crash>=-10 dB`) and a new binary
  `data/cymbal_crash_ride_clf.joblib` used only for coarse cymbal crash/ride; old
  `data/cymbal_clf.joblib` keeps hh_closed/hh_open. Training/eval script:
  `work/experiments/train_cymbal_crash_ride.py` (`work/stage1/cymbal_crash_ride_eval.log`).
- LOSO on 6 reference songs (corrected alignment): new model mean matched label accuracy .928; crash
  event P/R/F1 .817/.797/.807; ride .600/.736/.661. Old model: label accuracy .933; crash
  .729/.798/.762; ride .661/.728/.693. New model cuts false crash positives (crash P +8.8 pts,
  crash F1 +4.5 pts) while keeping crash recall (.797 vs .798); tradeoff: overall matched accuracy
  −0.5 pt, ride F1 −3.2 pts (mostly `nee`).
- `叁日蝴蝶` sanity (not trained on): crash labels 166→104, 200-220 s crash 57→29 (of 74 cymbal
  hits), all 38 force-crash strong-onset hits kept as crash. Regression test
  `CymbalCrashRideFeatureTest`.
- Regenerated all 11 main/extra outputs + `深淵` + 3 variants; every verify log reparsed
  `ALL CHECKS PASSED`. `叁日蝴蝶` `midi/drums.mid` and `Song.dawproject` Drums lane now have
  GM49 crash 104 / GM51 ride 182 (1525 notes; bar17 kick 66.5/67.0 intact), 200-220 s crash 29.
  Timbre after regeneration: bass 11/11 positive mean .966 vs .881; drums shared 8/11 .909 vs .887
  (+.023), all-frame .906 vs .859 (9/11); `深淵` bass .953 vs .877, drums shared .887 vs .819, all
  .973 vs .814. `PER_SONG_AUDIT.md` updated. `scripts/check.sh`: ruff clean, **276 Python tests**,
  29 frontend tests OK (`work/stage1/final_check.log`).
- Training/eval log: `work/stage1/cymbal_crash_ride_eval.log`; model `data/cymbal_crash_ride_clf.joblib`;
  export scripts include the new model file.

## Follow-up 2026-12-16 晚：主动理解声音 / 反事实修正 / 局部搜索（active.py）

用户要求把“主动理解声音、评估并调整扒谱”做成系统能力：反事实检查（删除/移动/时值/音高/换 grid，
用 stem 能量、pitch salience、chroma residual 比较）、多模型分歧定位（SwiftF0/GAME/Basic Pitch、
BTC/chroma、ADTOF/stem onset）、以 bar/beat 为单位的局部搜索（音频拟合 + 节奏先验 + 改动惩罚），
以及人类乐手编排先验（不可演奏的鼓组合、突然变密、反复小节略有差异应统一）。

- 实现：新增 `src/drumscribe/stage1/active.py`，默认接入 pipeline（`--no-active` 关闭）：
  - `PitchSalience`：4096 FFT 谐波 salience（低音区 ±1 半音 argmax 87.8%，2048 点仅 3.5%）+ 1024 点
    短时频带能量 gate（恢复 ~20 ms 时值定位）+ 带限/上升门控谱通量 onset（vocal 80–1200 Hz 抑制齿音）。
  - 单音轨目标（1/24 拍 cell）：`audio_fit (1−0.9·sn_eff / 0.65·gate) + onset prior (弱起音/未解释强起音)
    + 0.9 × edit_count`；按小节坐标下降，候选 delete/pitch/duration/move/split/merge；merge 因参考
    评测显示会合并真实重复音而默认关闭（保留为候选）。多模型：bass Basic Pitch 全音符事件、vocal SwiftF0
    二次意见；分歧与不确定项写 `review_queue.json/.md`（bar/beat/time/pitch/候选/原因/证据/严重度）。
  - 鼓：`DrumEvidence` 分频带通量证据（kick 30–150 / snare 150–2500 / tom 70–500 / high 4–11 kHz）；
    硬约束同一 slot ≤2 手部击打、仅一个 hi-hat 状态；反复小节按“占位骨架”聚类（不比较音色标签），
    多出击打仅在频带证据 <0.10 时移除（阈值扫描：≥0.25 会误删真实 ghost hits，nee .953→.944），
    缺失击打仅在频带证据 ≥0.35 且全带 onset 峰 ≥0.80 且目标下降时补齐；额外写鼓复核项。
  - 和弦：chroma 模板反事实评分与弱段/分歧复核项；自动重标默认关闭，因为 6 首参考 proxy 显示自动重标
    会下降（sunfaded 45 段重标 template .692→.658、root .797→.754、bass root .796→.682；Star-mine
    bass root .725→.628），按“只接受不破坏其它约束的修改”只列复核。
- 参考评测（6 首，参考谱）：
  - Bass F1 .748→.755 均值（5 升 1 平，无下降；Star .741→.749、GO .747→.753、ittai .728→.734、
    sunfaded .707→.721、itsudatte .810→.810、nee .755→.763）；主要来自纠错音高、删除静音幻影、
    时值修正。
  - Drums 细类事件 F1 .812→.813（±.001 级；Star .750→.752、GO .882→.884、ittai .704→.705、
    sunfaded .730→.729、itsudatte .853→.854、nee .953→.952）；coarse .863→.864；6 首 0–8 个超 2 手
    击打 slot 全部修复。
  - Chords proxies 不变（仅复核项）；Vocal 无参考谱，Star-mine 约 20–26 pitch / 23–24 duration /
    8–11 move / 5–8 split / 3–5 delete，约 80–100 条复核项（含辅音/气声噪声，需人工听检）。
  - 限制：4 首中文曲和 vocal 无参考谱；参考鼓谱本身有噪声/缺失；未做显式 swing ratio 网格搜索；
    和弦未自动重标；人声复核队列仍有噪声，不能当 ground truth。
- 集成/验证：`pipeline.py` 在鼓量化后、bass 覆盖补全后、vocal 量化后、chords 对齐后调用 active；
  `run_options` 记录 active；报告新增 Active critic 段；`verify_stage1.py` 鼓独立校验按 active 重新
  应用 `active.adjust_drums` 后逐音符比对；新增 `ActiveCriticTest` 5 测试；全量 Python tests **281**
  通过。评测脚本：`work/experiments/eval_active_reference.py`、`eval_drums_reference.py --saved`、
  `check_active_outputs.py`；日志 `work/stage1/active_reference*.log`、`active_unit_tests.log`。
  详细设计见 `docs/audio-to-daw-project.md` §12.21。

- 最终重生成/门禁：coverage guard 修复后全部 15 个输出重生成，verify 全部 `ALL CHECKS PASSED`
  (`final_verify.log`, `extra_verify.log`, `shenyuan_verify.log`, `startbar3/1_verify.log`, `nopdf_verify.log`)；
  `check_active_outputs.py` 全部通过（鼓可演奏性 0 冲突、叁日 bar17 kick 66.5/67.0 保留）；
  `active_saved_reference.log` 6 首保存输出均值 bass .748→.754（5 升 1 平），drums fine .812→.813、
  coarse .863→.864，chords 不变；timbre bass .969 vs .887 (+.082) 11/11 正、drums shared .909 vs .886
  (+.023) 8/11 正、all .906 vs .859 (9/11)；`scripts/check.sh` ruff + **281 Python tests** + 29 frontend
  (`work/stage1/final_check.log`)；`PER_SONG_AUDIT.md` 已用最终输出重生成。

## Follow-up 2026-12-17：DrumSep 六分轨辅助军鼓/嗵鼓重判与漏检补全

用户反馈《航行日记》鼓轨军鼓识别准确率低：许多军鼓漏检或被识别成嗵鼓；建议利用 MVSEP 详细鼓
分轨模型（每件鼓/镲片独立子轨）辅助判断漏检。

- 根因：① `stage1/mvsep_drumsep.py` 调用 MVSEP DrumSep（render_id 37, model_type 1）时只下载
  `toms/hh/ride/crash`，模型实际返回的 **kick/snare** 子轨被丢弃；② `drums_fine` 从未用 snare 子轨
  复核 ADTOF 的 tom 命中或从 snare 子轨找漏检军鼓（fine 只细化 cymbal/hihat/toms，snare/tom 粗类沿用
  ADTOF）。《航行日记》1277 原始命中中 205 个 tom 有 78 个 snare 子轨起音上升大于 toms 子轨
  （72 个 >3 dB；例 15.08 s tom_low snare 36.2 dB/toms 3.4 dB）；参考 6 首上同样存在 tom↔snare 误判
  与漏检，snare/toms 子轨起音电平（相对各自 p90）能把真实嗵鼓与误标/重复嗵鼓分开。
- 修复：`mvsep_drumsep.NEEDED` 扩为六条（kick/snare/toms/hh/ride/crash），旧 4 条缓存通过 `task.json`
  hash 向 MVSEP 补下载 kick/snare（已为全部 MVSEP 输出补齐，`prefetch_drumsep_six.log`）；
  `drums_fine.substem_paths(include_all=True)`；`label_fine` 调用新 `refine_with_substems`：
  - tom 命中满足 `lt<=-3 dB`、`ls>=-8 dB`、`ls-lt>=10 dB`、snare rise>=6 dB：无 60 ms 内 snare 则
    relabel snare，否则作为重复 ghost tom 移除；剩余 tom 重算 `tom_labels`；
  - 漏检军鼓：ADTOF snare 通道在隔离 snare 子轨上的激活峰（阈值 0.20，临时 WAV 运行后删除）+
    snare 子轨频谱通量峰（95 分位×1.0，rise>=16 dB、ls>=2、ls-lt>=10 dB），60 ms 去重后新增；
  - `drums.json.fine_labels.substem_refine` 记录 before/after 与计数，pipeline 日志打印。
- 参考评测：6 首参考歌曲 raw-event 消融 fine F1 .8134→.8190、coarse .8645→.8699、snare F1
  .8974→.9080、tom F1 .6801→.7099；保存输出（重生成后）drum 细类 F1 .8137→.8178、coarse
  .8647→.8685（Star .751→.757, GO .883→.890, ittai .704→.715, sunfaded .738→.741,
  itsudatte .853→.857, nee .953→.947）。
- 《航行日记》重生成：snare 233→269，tom 205→166（24 tom→snare、15 重复 tom 移除、12 snare 新增=5 ADTOF
  +7 spectral）；`midi/drums.mid` GM38=269、toms GM43/47/48=107/48/10；`verify_stage1.py` ALL CHECKS PASSED。
- 全量重生成 15 个输出并验证：6 份 verify 日志 ALL CHECKS PASSED；`check_active_outputs.log` ALL ACTIVE
  CHECKS PASSED；timbre bass 11/11 .969 vs .887 (+.082)，drums shared 6/11 .905 vs .889 (+.016)、
  all .902 vs .860 (9/11)，深淵 .964/.885、.886/.817、.973/.814；`PER_SONG_AUDIT.md` 更新；新增
  `SubstemRefineTest` 2 测试、`MvsepDrumsepTest` 六分轨更新，`scripts/check.sh` ruff + **283 Python
  tests** + 29 frontend (`work/stage1/final_check.log`)。限制：中文曲无参考谱；规则阈值手工校准；
  `nee` 保存 F1 轻微下降 .006；极弱/被掩蔽军鼓仍可能漏检。

## 2026-12-17 追加：Cubase 采样率统一、贝斯滑音、军鼓边击、WebDAW Agent 平台

- **采样率**：用户导入 Cubase 后《Mix (reference)》与四条 MIDI 轨频率偏低。根因：48 kHz 原曲《航行日记》
  《叁日蝴蝶》的 `audio/mix.wav` 是 48000 Hz，其余分轨/preview/Serum 样本是 44100 Hz；Cubase 15 DAWproject
  导入新建工程 44.1 kHz（合成探针 Project Setup 实证），48 kHz clip 被当 44.1 kHz 播放（×44100/48000 =
  −1.46 半音）。Serum 2.0.16 离线渲染交付的 `.vstpreset` 在 44.1/48/88.2/96 kHz 宿主下 C4 均为 261.9–262.1 Hz
  （正确；32 kHz 宿主异常偏低为插件限制）。修复：`stems.prepare` 默认统一 44100 Hz（`--sample-rate 0` 保留
  原生）、`Options.sample_rate=44100`、`preview.render(sample_rate=)`、`serum_patch._ensure_rate` 统一样本率、
  pipeline `sample_rate_check` 警告、`verify_stage1.py` 混合采样率硬门禁；所有 15 输出重新生成后 audio/Serum
  全部 44100 Hz，verify 通过。测试 `StemsTest.test_mixed_rates_normalized_to_canonical_44100`、
  `SerumPatchTest.test_ensure_rate_resamples_sample_to_project_rate`。
- **贝斯滑音**：新增 `stage1/articulation.py`（SwiftF0 F0 单调滑音 + 起止稳定 + 内部 onset 门控 → 量化音符
  `slide_from/slide_to/slide_beats` + legato）；`notation.py` 写 RPN ±12 半音 + pitchwheel 斜坡到
  `bass.mid`/`Song_instruments.mid`/`bass_preview.mid`（preview WAV 真正滑音）和 MusicXML `<glissando>`；
  DAWproject Note XSD 无弯音，只能 legato 双音。6 首参考曲检出 69 处（10/10/19/13/5/12），bass 参考 F1 不变。
  测试 `SlideArticulationTest` 3 项。
- **军鼓边击（GM37）**：`drums_fine._cross_stick_features/is_cross_stick`：snare 子轨 0–60ms 谱质心≥750、
  click_share≥10^(−0.8)、0–50→80–200ms 衰减 ≤ −26 dB；初版 −21 dB + 极亮备用规则在检出命中上误标踩镲串音
  （Star 9 FP、深淵 114），收紧后保存输出参考：精度 1.000、召回 0.438（14/32，均来自 GO-MY-WAY；Star intro
  17 个边击原始 ADTOF 无 snare 命中）；中文曲边击：航行 28、叁日 12、天海 6、single 4、深淵 2；日志
  `work/stage1/cross_stick_reference.log`。
- **WebDAW Agent 平台**：调查计划 `docs/stage1-web-platform-plan.md`；新增 `ui/stage1_api.py`（项目列表/详情/
  review 过滤/analysis/文件下载/job 提交与上传/进度日志，路径白名单防穿越，沿用只读/远端写保护）、
  `static/core/stage1.js` + `#stage1` 面板/路由/曲目库按钮（项目列表、概览、12 音频播放器、复核队列表格点击
  试听、分析 JSON、运行表单）、`scripts/stage1_agent.py`（标准库 CLI：list/show/review/analysis/download/run/
  jobs/job）、`tests/test_stage1_platform.py` 7 项、`tests/frontend/stage1.test.cjs` 2 项；Headless Edge CDP 实测
  全部标签页 0 JS 错误。README 增加 Stage 1 拆解台说明。注意：viewer 启动会继续执行默认曲库里的未完成练习
  任务，测试平台请用 `--library <临时空目录>`。
- **门禁**（重生成全部 15 输出后）：`final_gates.py` 6 份 verify 日志 ALL CHECKS PASSED、`check_active_outputs.log`
  ALL ACTIVE CHECKS PASSED、timbre 复测；`eval_saved_reference.py` 保存输出 bass/drum/chord 参考指标不变；`eval_cross_stick.py`
  `cross_stick_reference.log`；`PER_SONG_AUDIT.md` 重新生成；`scripts/check.sh` ruff + **297 Python tests** +
  31 frontend tests（`work/stage1/final_check.log`）；`--sample-rate` 默认 44100 记录进 §12.23。
- **限制**：Cubase 四条 MIDI 轨偏低未能离线复现（统一采样率后请用户复导入确认）；DAWproject 无 pitch bend；
  滑音检测保守；边击仅 GO 有参考正例、召回 0.438；Stage 2 未开始（等待用户明确同意）。

## 2026-12-17 Cubase 实测回归：SFZ opcode 顺序 + 贝斯延音 loop + 滑音 transit 清理

- **实际根因（四条 MIDI 轨偏低）**：Cubase 探针导入/导出实测（`drumscribe_probe_check2/3`）暴露 Bass ~26 Hz、
  鼓 0.25× 速；DawDreamer 加载 raw `.state` 对照确认 **Serum 2 embedded-SFZ 忽略 `sample=` 之后的所有
  opcode**（`pitch_keycenter/lokey/hikey/loop_mode` 失效 → 全部 zone 根音 C4）。修复 `serum_patch.build_from_manifest`、
  `synthparts.write_sfz` 把 opcode 放 `sample=` 前；`verify_stage1.py` 硬门禁 + `SerumPatchTest` 顺序断言。
  15 个输出的 60 个 patch（`serum/*` 与 ZIP 内 `plugins/serum_*.vstpreset`）全部重建。
- **贝斯延音**：`bass_kit` 单次采样 0.16–0.5 s 无 loop，Cubase 实测 E2 长音 0.21 s 后静音；新增
  `serum_patch._short_bass_loop`（整周期/过零相位对齐 sustain loop）作为 bass `_loop_for` 回退，15 个输出共
  255 个 bass zone 写 loop 并重建 patch。DawDreamer `.state` 渲染 p40/p36/p48 保持到 3.3 s，f0 82.8/65.6/127.0 Hz。
- **滑音清理**：`detect_bass_slides` 删除音高严格位于 source→target 之间的 transit 中间音（实际 3 处：
  Star-mine 2、itsudatte 1；GO 同音重复保留）并把 source 延长到 target 起点；`_slide_events` 斜坡起点钳制在
  source note-on（新增 2 项测试）。Star-mine/itsudatte 重生成。
- **Cubase 复测**：探针 `drumscribe_probe_check4/Mixdown/ProbeExport4.wav`（44.1 kHz）：Mix 440.16、Preview
  660.18、Chords C4 262.09、Bass E2 82.78（10.3–11.8 s 持续）、滑音双音 C2 65.56 → E2 82.88（持续）、
  鼓 38/37/36/38 质心 168/2256/75/168 与原始采样一致。真实工程 `single_file_test/Song.dawproject` 导入
  Cubase 导出 44.1 kHz Mixdown 正常（4–44 s 有声）；单通道导出 Lead Vocal 轨道 YIN 与 MIDI 音符比值
  1.001–1.019。探针工程目录：`Cubase Projects/drumscribe_probe_check3|4`、`drumscribe_real_single`。
- **仍未解决/限制**：边击 recall 0.438（Star-mine 17 个参考边击原始命中是 kick/hihat/tom，无 snare 候选；
  spectral-click 新增原型 3tp/5fp 未启用）；DAWproject 1.0 `<Note>` 无 pitch bend，Cubase 工程内仍只能
  legato 双音（transit 已清掉，变成两音连续），真正弯音在 `midi/bass.mid` / preview；Stage 2 未开始。
