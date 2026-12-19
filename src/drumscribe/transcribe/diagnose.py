"""Project diagnosis for the AI review agent.

Turns audio evidence into compact, machine-readable findings the agent can act on:

* active-audit: are the edits active.py accepted still present in the project, and does
  the audio still support them (possible over-edits)?
* pattern-groups: repeated-rhythm bars whose details disagree (majority template vs outlier),
  with audio-evidence scoring for the current bar vs the template.
* coverage: active stem energy / onsets / detector candidates not covered by current notes,
  plus harmonic segments with weak confidence and audio stems with no track at all.
* review/audit summaries.

All coordinates in the output are project beats / project bars.  Audio evidence is scored
through the cached public API in evidence.py.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from . import active, audit, evidence
from .coords import Coords, load_coords

_ROLE_OF_NAME = {
    "drums": "drums", "drum": "drums", "drum kit": "drums", "鼓": "drums",
    "bass": "bass", "贝斯": "bass", "bass guitar": "bass",
    "lead vocal": "vocal", "lead vocals": "vocal", "vocal": "vocal", "vocals": "vocal",
    "人声": "vocal", "主唱": "vocal",
    "chords": "chords", "chord": "chords", "piano": "chords", "keys": "chords", "和弦": "chords",
}
_KNOWN_STEMS = {"mix.wav", "drums.wav", "bass.wav", "lead_vocal.wav", "vocals.wav", "vocal.wav",
                "guitar.wav", "piano.wav", "other.wav", "back_vocal.wav"}
_MONO_BANDS = {"bass": (30.0, 500.0), "vocal": (65.0, 4000.0)}
_MONO_SIDECARS = {"bass": ("bass_bp_onsets.json", "bass_bp_notes.json"), "vocal": ("vocals_game.json",)}


def _read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _role_of(track: dict) -> str | None:
    if track.get("kind") != "notes":
        return None
    role = track.get("role")
    if role in ("drums", "bass", "vocal", "chords"):
        return role
    if role == "vocals":
        return "vocal"
    return _ROLE_OF_NAME.get(str(track.get("name") or "").strip().lower())


def _track_notes(model: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for tr in model.get("tracks") or []:
        role = _role_of(tr)
        if role is None:
            continue
        notes = [dict(n) for n in (tr.get("notes") or [])]
        notes.sort(key=lambda n: (float(n["time"]), int(n["pitch"]), float(n["duration"])))
        out[role] = {"track_id": tr.get("id"), "name": tr.get("name"), "notes": notes}
    return out


def _bar_of(coords: Coords, project_beat: float) -> int:
    return int(np.floor(float(project_beat) / coords.bpb + 1e-9)) + 1


def _in_bars(coords: Coords, beat: float, bar_start: int | None, bar_end: int | None) -> bool:
    b = _bar_of(coords, beat)
    if bar_start is not None and b < bar_start:
        return False
    if bar_end is not None and b > bar_end:
        return False
    return True


def _audio_stem(project_dir: Path, role: str) -> Path | None:
    names = {
        "bass": ("bass.wav",), "drums": ("drums.wav",),
        "vocal": ("lead_vocal.wav", "vocals.wav", "vocal.wav"),
        "chords": ("guitar.wav", "piano.wav", "other.wav", "mix.wav"),
    }.get(role, ())
    d = Path(project_dir) / "audio"
    if role == "chords":
        paths = [d / n for n in names if (d / n).is_file()]
        return paths[0] if paths else None
    for n in names:
        if (d / n).is_file():
            return d / n
    return None


# ---------------------------------------------------------------- active audit


def _note_key(n: dict) -> tuple:
    return (round(float(n["time"]), 4), round(float(n["duration"]), 4), int(n["pitch"]))


def _find_note(notes: list[dict], time: float, pitch: int | None = None, dur: float | None = None,
               tol: float = 0.06) -> dict | None:
    for n in notes:
        if abs(float(n["time"]) - time) > tol:
            continue
        if pitch is not None and int(n["pitch"]) != int(pitch):
            continue
        if dur is not None and abs(float(n["duration"]) - dur) > max(0.06, 0.25 * dur):
            continue
        return n
    return None


def _edit_status(edit: dict, notes: list[dict], coords: Coords) -> str:
    op = str(edit.get("op") or "")
    before = edit.get("before")
    after = edit.get("after")
    if isinstance(before, dict) and "start" in before:
        pb = coords.to_project_beat(float(before["start"]))
        dur = float(before.get("dur") or 0.0)
        pitch = int(before.get("pitch")) if before.get("pitch") is not None else None
        if op == "delete" or after is None:
            return "applied" if _find_note(notes, pb, pitch) is None else "reverted"
        if isinstance(after, dict) and "start" in after:
            apb = coords.to_project_beat(float(after["start"]))
            apitch = int(after["pitch"]) if after.get("pitch") is not None else pitch
            adur = float(after.get("dur") or dur)
            if _find_note(notes, apb, apitch, adur) is not None:
                return "applied"
            if _find_note(notes, pb, pitch, dur) is not None:
                return "reverted"
            return "changed"
        if isinstance(after, dict) and "parts" in after:
            parts = after.get("parts") or []
            ok = all(_find_note(notes, coords.to_project_beat(float(p[0])), pitch) is not None
                     for p in parts if isinstance(p, (list, tuple)) and p)
            if ok and parts:
                return "applied"
            if _find_note(notes, pb, pitch, dur) is not None:
                return "reverted"
            return "changed"
    return "not_checked"


def _active_audit(project_dir: Path, coords: Coords, tracks: dict[str, dict],
                  tempo_beats: list[float], *, part: str = "",
                  bar_start: int | None = None, bar_end: int | None = None) -> dict:
    data = _read_json(project_dir / "analysis" / "active_adjustments.json", {}) or {}
    edits = data.get("edits") or []
    summary = data.get("summary") or {}
    items: list[dict] = []
    counts: dict[str, int] = {}
    flagged: list[dict] = []
    for i, e in enumerate(edits):
        p = str(e.get("part") or "")
        if part and p != part:
            continue
        bar = e.get("bar")
        if bar_start is not None and isinstance(bar, int) and bar < bar_start:
            continue
        if bar_end is not None and isinstance(bar, int) and bar > bar_end:
            continue
        role = p
        notes = (tracks.get(role) or {}).get("notes") or []
        status = _edit_status(e, notes, coords)
        counts[status] = counts.get(status, 0) + 1
        item = {"index": i, "part": p, "op": e.get("op"), "bar": e.get("bar"),
                "beat_in_bar": e.get("beat_in_bar"), "before": e.get("before"),
                "after": e.get("after"), "objective_delta": e.get("objective_delta"),
                "reason": e.get("reason"), "status": status}
        # Re-check mono evidence on applied edits: does the current pitch still beat the old one?
        if status == "applied" and role in ("bass", "vocal") and isinstance(e.get("before"), dict) \
                and isinstance(e.get("after"), dict) and "start" in e["after"]:
            wav = _audio_stem(project_dir, role)
            try:
                if wav is None or not tempo_beats:
                    raise FileNotFoundError("no stem")
                ev = evidence.mono_evidence(role, wav, tempo_beats)
                raw_start = float(e["after"]["start"])
                dur = float(e["after"].get("dur") or e["before"].get("dur") or 0.25)
                c0 = int(round(raw_start * active.CELLS_PER_BEAT))
                c1 = int(round((raw_start + dur) * active.CELLS_PER_BEAT))
                cur_pitch = int(e["after"].get("pitch", e["before"].get("pitch")))
                old_pitch = int(e["before"].get("pitch", cur_pitch))
                cur_sal = ev.mean_sn(cur_pitch, c0, c1)
                old_sal = ev.mean_sn(old_pitch, c0, c1)
                evinfo = {"current_salience": round(cur_sal, 3), "before_pitch_salience": round(old_sal, 3)}
                item["evidence_now"] = evinfo
                if old_pitch != cur_pitch and old_sal > cur_sal + 0.08:
                    item["flag"] = "possible-over-edit"
                    flagged.append({"index": i, "part": p, "bar": e.get("bar"), "op": e.get("op"),
                                    "reason": "before-pitch salience is higher than current",
                                    "evidence": evinfo})
            except Exception:
                pass
        items.append(item)
    return {"summary": summary, "checked": len(items), "status_counts": counts,
            "items": items[:600], "flagged": flagged[:60],
            "note": "status compares active_adjustments before/after with current project notes"}


# ---------------------------------------------------------------- pattern groups


def _bar_groups(coords: Coords, role: str, notes: list[dict]) -> list[dict]:
    bpb = coords.bpb
    by_bar: dict[int, list[dict]] = {}
    for n in notes:
        t = float(n["time"])
        if t < -1e-6:
            continue
        bar = int(np.floor(t / bpb + 1e-9)) + 1
        by_bar.setdefault(bar, []).append(n)
    rhythm_buckets: dict[tuple, dict[int, list[dict]]] = {}
    for bar, ns in by_bar.items():
        if bar < 1:
            continue
        bar_start = (bar - 1) * bpb
        rel = [(round((float(n["time"]) - bar_start) * 4) / 4, n) for n in ns]
        rhythm = tuple(round(rel_t, 3) for rel_t, _ in rel)
        if len(rhythm) < 1:
            continue
        rhythm_buckets.setdefault(rhythm, {})[bar] = ns
    groups = []
    for rhythm, bars in rhythm_buckets.items():
        if len(bars) < 3:
            continue
        # full pattern relative to bar start
        patterns: dict[tuple, list[int]] = {}
        for bar, ns in bars.items():
            bar_start = (bar - 1) * bpb
            pat = tuple(sorted((round(float(n["time"]) - bar_start, 3),
                                round(float(n["duration"]), 3), int(n["pitch"]))
                               for n in ns))
            patterns.setdefault(pat, []).append(bar)
        if len(patterns) < 2:
            continue
        majority_pat, majority_bars = max(patterns.items(), key=lambda kv: (len(kv[1]), -min(kv[1])))
        if len(majority_bars) < 2:
            continue
        outliers = sorted(b for pat, bs in patterns.items() if pat != majority_pat for b in bs)
        if not outliers:
            continue
        groups.append({
            "role": role, "rhythm_slots": [round(x, 3) for x in rhythm],
            "bars": sorted(bars), "majority_bars": sorted(majority_bars),
            "majority_count": len(majority_bars), "outlier_bars": outliers,
            "majority_pattern": [{"offset": o, "duration": d, "pitch": p} for o, d, p in majority_pat],
            "pattern_variants": sum(1 for pat in patterns if pat != majority_pat),
        })
    groups.sort(key=lambda g: (-g["majority_count"], g["outlier_bars"][0]))
    return groups


def _drum_bar_hybrid(cur: list[dict], template: list[dict], coords: Coords, ev) -> tuple[list[dict] | None, list[dict]]:
    """Keep current drum notes where they match the audio better, adopt template notes where substem evidence supports it."""
    cur_index = {id(n): i for i, n in enumerate(cur)}
    by_t_cur: dict[float, list[dict]] = {}
    by_t_tpl: dict[float, list[dict]] = {}
    for n in cur:
        by_t_cur.setdefault(round(float(n["time"]), 4), []).append(n)
    for n in template:
        by_t_tpl.setdefault(round(float(n["time"]), 4), []).append(n)
    replace: dict[int, dict] = {}
    remove: set[int] = set()
    added: list[dict] = []
    changes: list[dict] = []
    for t in sorted(set(by_t_cur) | set(by_t_tpl)):
        cns = sorted(by_t_cur.get(t, []), key=lambda n: int(n["pitch"]))
        tns = sorted(by_t_tpl.get(t, []), key=lambda n: int(n["pitch"]))
        used_c: set[int] = set()
        used_t: set[int] = set()
        for i, cn in enumerate(cns):
            for j, tn in enumerate(tns):
                if j not in used_t and int(cn["pitch"]) == int(tn["pitch"]):
                    used_c.add(i)
                    used_t.add(j)
                    break
        rem_c = [i for i in range(len(cns)) if i not in used_c]
        rem_t = [j for j in range(len(tns)) if j not in used_t]
        sec = coords.to_seconds(t)
        for i, j in zip(rem_c, rem_t):
            cn, tn = cns[i], tns[j]
            kc, kt = evidence.gm_drum_key(int(cn["pitch"])), evidence.gm_drum_key(int(tn["pitch"]))
            ec, et = ev.evidence(kc, sec), ev.evidence(kt, sec)
            supported = (et >= active.DRUM_HIT_EXPECT
                         and (ec < active.DRUM_HIT_EXPECT or et >= ec + evidence.DRUM_SWAP_MIN_GAIN))
            fav = "template" if et > ec + 1e-6 else ("current" if ec > et + 1e-6 else "tie")
            changes.append({"kind": "swap", "time": t, "current_pitch": int(cn["pitch"]),
                            "template_pitch": int(tn["pitch"]), "current_key": kc, "template_key": kt,
                            "current_evidence": round(float(ec), 3), "template_evidence": round(float(et), 3),
                            "favours": fav, "supported": bool(supported)})
            if supported:
                replace[cur_index[id(cn)]] = dict(tn)
        for j in rem_t[len(rem_c):]:
            tn = tns[j]
            kt = evidence.gm_drum_key(int(tn["pitch"]))
            et = ev.evidence(kt, sec)
            peak = ev.peak_near(sec, 0.06)
            supported = et >= active.DRUM_HIT_EXPECT or (peak >= 0.9 and et >= 0.35)
            changes.append({"kind": "add", "time": t, "template_pitch": int(tn["pitch"]),
                            "template_key": kt, "template_evidence": round(float(et), 3),
                            "favours": "template", "supported": bool(supported)})
            if supported:
                added.append(dict(tn))
        for i in rem_c[len(rem_t):]:
            cn = cns[i]
            kc = evidence.gm_drum_key(int(cn["pitch"]))
            ec = ev.evidence(kc, sec)
            supported = ec <= evidence.DRUM_LOW_EVIDENCE_REMOVE
            changes.append({"kind": "remove", "time": t, "current_pitch": int(cn["pitch"]),
                            "current_key": kc, "current_evidence": round(float(ec), 3),
                            "favours": "template", "supported": bool(supported)})
            if supported:
                remove.add(cur_index[id(cn)])
    if not changes:
        return None, []
    hybrid = ([replace[idx] if idx in replace else dict(n) for idx, n in enumerate(cur) if idx not in remove]
              + added)
    hybrid.sort(key=lambda n: (float(n["time"]), int(n["pitch"]), float(n["duration"])))
    return hybrid, changes


def _pattern_diagnosis(project_dir: Path, coords: Coords, tracks: dict[str, dict],
                       tempo_beats: list[float], *, part: str = "",
                       bar_start: int | None = None, bar_end: int | None = None,
                       max_groups: int = 40, max_outliers: int = 120) -> list[dict]:
    roles = [r for r in ("drums", "bass", "vocal") if not part or r == part]
    out: list[dict] = []
    scored = 0
    for role in roles:
        tinfo = tracks.get(role)
        if not tinfo or not tinfo.get("notes"):
            continue
        notes = tinfo["notes"]
        ev_drum = None
        if role == "drums":
            try:
                ev_drum = evidence.project_drum_evidence(project_dir)
            except Exception:  # noqa: BLE001
                ev_drum = None
        groups = _bar_groups(coords, role, notes)
        for gi, g in enumerate(groups):
            if len(out) >= max_groups:
                return out
            group_notes = [n for n in notes if _bar_of(coords, float(n["time"])) in set(g["bars"])]
            g2 = {"group_id": f"{role}-g{gi}", "role": role, "track_id": tinfo.get("track_id"),
                  "rhythm_slots": g["rhythm_slots"], "bars": g["bars"][:120],
                  "majority_bars": g["majority_bars"][:120], "majority_count": g["majority_count"],
                  "majority_pattern": g["majority_pattern"], "outliers": []}
            for bar in g["outlier_bars"]:
                if bar_start is not None and bar < bar_start:
                    continue
                if bar_end is not None and bar > bar_end:
                    continue
                if len(g2["outliers"]) >= max_outliers:
                    break
                bar_lo, bar_hi = (bar - 1) * coords.bpb, bar * coords.bpb
                cur = [n for n in notes if bar_lo - 1e-6 <= float(n["time"]) < bar_hi - 1e-6]
                template = [{"time": round(bar_lo + float(p["offset"]), 4),
                             "duration": float(p["duration"]), "pitch": int(p["pitch"]),
                             "velocity": 90, "channel": 9 if role == "drums" else 0}
                            for p in g["majority_pattern"]]
                cur_keys = {_note_key(n) for n in cur}
                tpl_keys = {_note_key(n) for n in template}
                diff = {
                    "missing_from_current": [{"time": k[0], "duration": k[1], "pitch": k[2]}
                                             for k in sorted(tpl_keys - cur_keys)][:16],
                    "extra_in_current": [{"time": k[0], "duration": k[1], "pitch": k[2]}
                                         for k in sorted(cur_keys - tpl_keys)][:16],
                }
                outl = {"bar": bar, "notes": [{k: n[k] for k in ("time", "duration", "pitch", "velocity") if k in n}
                                              for n in cur],
                        "template_notes": template, "diff": diff}
                hybrid = None
                if ev_drum is not None:
                    hybrid, changes = _drum_bar_hybrid(cur, template, coords, ev_drum)
                    if changes:
                        outl["note_changes"] = changes
                    if hybrid is not None and {_note_key(n) for n in hybrid} != cur_keys:
                        outl["hybrid_notes"] = hybrid
                        hybrid = hybrid if hybrid else None
                if scored < max_outliers and tempo_beats:
                    try:
                        base_others = [n for n in group_notes if _bar_of(coords, float(n["time"])) != bar]
                        sc = evidence.score_project_edit(
                            project_dir, role, group_notes, base_others + template,
                            bar_start=bar, bar_end=bar)
                        delta_tpl = float(sc["delta"])
                        outl["evidence"] = {
                            "cost_current": sc["cost_before"], "cost_template": sc["cost_after"],
                            "delta_template_vs_current": round(delta_tpl, 4),
                            "favours": "template" if delta_tpl < -1e-6 else
                                       ("current" if delta_tpl > 1e-6 else "tie"),
                        }
                        best_delta, best_name, best_notes = delta_tpl, "template", template
                        if outl.get("hybrid_notes") is not None:
                            sh = evidence.score_project_edit(
                                project_dir, role, group_notes,
                                base_others + outl["hybrid_notes"], bar_start=bar, bar_end=bar)
                            delta_h = float(sh["delta"])
                            outl["hybrid_evidence"] = {
                                "delta_hybrid_vs_current": round(delta_h, 4),
                                "favours": "hybrid" if delta_h < -1e-6 else
                                           ("current" if delta_h > 1e-6 else "tie"),
                            }
                            if delta_h < best_delta - 1e-9:
                                best_delta, best_name, best_notes = delta_h, "hybrid", outl["hybrid_notes"]
                        if best_delta < -1e-6:
                            outl["recommended"] = best_name
                            outl["recommended_notes"] = best_notes
                            outl["recommended_delta"] = round(best_delta, 4)
                        else:
                            outl["recommended"] = "current"
                        scored += 1
                    except Exception as e:  # noqa: BLE001
                        outl["evidence_error"] = f"{type(e).__name__}: {e}"
                g2["outliers"].append(outl)
            if g2["outliers"]:
                g2["outlier_bars"] = [o["bar"] for o in g2["outliers"]]
                out.append(g2)
    return out


# ---------------------------------------------------------------- coverage


def _bar_span(tempo_beats: list[float], coords: Coords, bar: int) -> tuple[float, float]:
    return coords.to_seconds((bar - 1) * coords.bpb), coords.to_seconds(bar * coords.bpb)


def _mono_coverage(project_dir: Path, role: str, notes: list[dict], coords: Coords,
                   tempo_beats: list[float], *, bar_start: int | None = None,
                   bar_end: int | None = None, max_gaps: int = 80,
                   max_events: int = 80) -> dict:
    wav = _audio_stem(project_dir, role)
    out: dict = {"role": role, "gaps": [], "unmatched_detections": []}
    if wav is None:
        out["error"] = "no stem audio"
        return out
    try:
        t, e = audit._band_envelope(wav, *_MONO_BANDS[role])
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    if not len(e):
        return out
    scale = float(np.percentile(e, 95)) + 1e-9
    active_mask = e >= max(scale * 0.06, float(np.percentile(e, 60)) * 0.12)
    lo_bar = max(1, int(bar_start or 1))
    hi_bar = int(bar_end) if bar_end else coords.total_bars()
    covered = np.zeros(len(e), bool)
    for n in notes:
        s = coords.to_seconds(float(n["time"]))
        en = coords.to_seconds(float(n["time"]) + float(n["duration"]))
        a = max(0, int(np.searchsorted(t, s)))
        b = min(len(e), max(a + 1, int(np.searchsorted(t, en))))
        covered[a:b] = True
    for bar in range(lo_bar, hi_bar + 1):
        s, en = _bar_span(tempo_beats, coords, bar)
        a = int(np.searchsorted(t, s))
        b = int(np.searchsorted(t, en))
        if b <= a:
            continue
        act = active_mask[a:b]
        act_n = int(act.sum())
        if act_n < 3:
            continue
        unc = int((act & ~covered[a:b]).sum())
        frac = unc / float(act_n)
        if frac >= 0.35:
            frame_s = float(np.median(np.diff(t))) if len(t) > 1 else 0.0
            out["gaps"].append({"bar": bar, "active_seconds": round(act_n * frame_s, 3),
                                "uncovered_seconds": round(unc * frame_s, 3),
                                "uncovered_fraction": round(frac, 3)})
            if len(out["gaps"]) >= max_gaps:
                break
    # Detector events not represented in the current note list (exact or octave within 120 ms).
    proj_notes = [(coords.to_seconds(float(n["time"])), int(n["pitch"]),
                   coords.to_seconds(float(n["time"]) + float(n["duration"]))) for n in notes]

    def matched(time_s: float, pitch: int | None, end_s: float | None = None) -> bool:
        for ns, npitch, ne in proj_notes:
            if pitch is not None and not (abs(pitch - npitch) in (0, 12) or abs(pitch - npitch) == 12):
                continue
            if abs(ns - time_s) <= 0.12:
                return True
            if end_s is not None and ns < end_s and time_s < ne:
                return True
        return False

    if role == "bass":
        for evt in (_read_json(project_dir / "analysis" / "bass_bp_onsets.json", []) or []):
            try:
                time_s, pitch = float(evt[0]), int(evt[1])
            except Exception:
                continue
            pb = coords.from_seconds(time_s)
            if not _in_bars(coords, pb, bar_start, bar_end):
                continue
            if not matched(time_s, pitch):
                out["unmatched_detections"].append({"bar": _bar_of(coords, pb), "time_s": round(time_s, 3),
                                                    "pitch": pitch, "source": "bass_bp_onsets"})
                if len(out["unmatched_detections"]) >= max_events:
                    break
        if not out["unmatched_detections"]:
            for evt in (_read_json(project_dir / "analysis" / "bass_bp_notes.json", []) or []):
                try:
                    time_s, end_s, pitch = float(evt[0]), float(evt[1]), int(evt[2])
                except Exception:
                    continue
                pb = coords.from_seconds(time_s)
                if not _in_bars(coords, pb, bar_start, bar_end):
                    continue
                if not matched(time_s, pitch, end_s):
                    out["unmatched_detections"].append({"bar": _bar_of(coords, pb), "time_s": round(time_s, 3),
                                                        "end_s": round(end_s, 3), "pitch": pitch,
                                                        "source": "bass_bp_notes"})
                    if len(out["unmatched_detections"]) >= max_events:
                        break
    else:
        for evt in (_read_json(project_dir / "analysis" / "vocals_game.json", []) or []):
            try:
                time_s, end_s, pitch = float(evt[0]), float(evt[1]), int(round(float(evt[2])))
            except Exception:
                continue
            pb = coords.from_seconds(time_s)
            if not _in_bars(coords, pb, bar_start, bar_end):
                continue
            # only report sustained events (>= 60 ms) to avoid tiny tracker specks
            if end_s - time_s < 0.06:
                continue
            if not matched(time_s, pitch, end_s):
                out["unmatched_detections"].append({"bar": _bar_of(coords, pb), "time_s": round(time_s, 3),
                                                    "end_s": round(end_s, 3), "pitch": pitch,
                                                    "source": "vocals_game"})
                if len(out["unmatched_detections"]) >= max_events:
                    break
    return out


def _drum_coverage(project_dir: Path, notes: list[dict], coords: Coords,
                   *, bar_start: int | None = None, bar_end: int | None = None,
                   max_events: int = 100) -> dict:
    out: dict = {"role": "drums", "missing_onsets": []}
    wav = _audio_stem(project_dir, "drums")
    if wav is None:
        out["error"] = "no drum stem"
        return out
    try:
        ev = evidence.project_drum_evidence(project_dir)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    out["substem_evidence"] = bool(getattr(ev, "substem_names", []))
    if hasattr(ev, "prepare"):
        try:
            ev.prepare(list(getattr(ev, "peak_times", [])) +
                       [coords.to_seconds(float(n["time"])) for n in notes])
        except Exception:
            pass
    hits = [(coords.to_seconds(float(n["time"])), int(n["pitch"])) for n in notes]
    for pt, ps in zip(ev.peak_times, ev.peak_strength):
        if ps < 0.80:
            continue
        pb = coords.from_seconds(pt)
        if not _in_bars(coords, pb, bar_start, bar_end):
            continue
        if any(abs(pt - ht) <= 0.06 for ht, _p in hits):
            continue
        attribute = ev.attribute_peak(pt, max_keys=4) if hasattr(ev, "attribute_peak") else []
        keys = ("kick", "snare", "tom_high", "hh_closed", "hh_open", "ride", "crash")
        bands = {k: round(float(ev.evidence(k, pt)), 2) for k in keys}
        if attribute:
            likely_key = attribute[0]["key"]
            likely_family = attribute[0]["family"]
        else:
            likely_key = max(bands.items(), key=lambda kv: kv[1])[0]
            likely_family = evidence.active.DrumEvidence.family(likely_key)
        out["missing_onsets"].append({"bar": _bar_of(coords, pb), "time_s": round(float(pt), 3),
                                      "strength": round(float(ps), 3), "likely_family": likely_family,
                                      "likely_key": likely_key,
                                      "likely_pitch": evidence.gm_pitch_for_drum_key(likely_key),
                                      "attribute": attribute, "evidence": bands})
        if len(out["missing_onsets"]) >= max_events:
            break
    return out


def _chord_coverage(project_dir: Path, coords: Coords, *, bar_start: int | None = None,
                    bar_end: int | None = None, max_segments: int = 60) -> dict:
    out: dict = {"role": "chords", "low_confidence": []}
    segs = _read_json(project_dir / "analysis" / "chords.json", []) or []
    for seg in segs:
        try:
            conf = float(seg.get("confidence", 1.0))
            sb = float(seg.get("start_beat", 0.0))
        except Exception:
            continue
        if conf >= 0.45:
            continue
        pb = coords.to_project_beat(sb)
        if not _in_bars(coords, pb, bar_start, bar_end):
            continue
        out["low_confidence"].append({"bar": _bar_of(coords, pb), "symbol": seg.get("symbol"),
                                      "confidence": round(conf, 3),
                                      "start_beat": sb, "end_beat": seg.get("end_beat")})
        if len(out["low_confidence"]) >= max_segments:
            break
    return out


def _extra_stems(project_dir: Path, tracks: dict[str, dict]) -> list[dict]:
    d = Path(project_dir) / "audio"
    if not d.is_dir():
        return []
    roles_present = {r for r, info in tracks.items() if info.get("notes")}
    out = []
    for p in sorted(d.iterdir()):
        if not p.is_file() or p.suffix.lower() not in (".wav", ".flac", ".mp3"):
            continue
        name = p.name.lower()
        if name.endswith("_preview.wav"):
            continue
        if name not in _KNOWN_STEMS:
            out.append({"file": f"audio/{p.name}", "reason": "audio stem has no corresponding project track"})
        elif name.startswith(("guitar.", "piano.", "other.")):
            continue  # harmonic stems feed the chord detector rather than their own track
        elif name.startswith(("lead_vocal.", "vocals.", "vocal.")) and "vocal" not in roles_present:
            out.append({"file": f"audio/{p.name}", "reason": "vocal stem exists but no vocal track is present"})
        elif name.startswith("bass.") and "bass" not in roles_present:
            out.append({"file": f"audio/{p.name}", "reason": "bass stem exists but no bass track is present"})
        elif name.startswith("drums.") and "drums" not in roles_present:
            out.append({"file": f"audio/{p.name}", "reason": "drum stem exists but no drum track is present"})
    return out


# ---------------------------------------------------------------- entry point


def diagnose_project(project_dir: Path, model: dict, *, part: str = "", bar_start: int | None = None,
                     bar_end: int | None = None) -> dict:
    """Return a compact diagnosis of one project for the agent review session."""
    pd = Path(project_dir)
    coords = load_coords(pd)
    tempo = _read_json(pd / "analysis" / "tempo.json", {}) or {}
    beats = [float(x) for x in (tempo.get("beats") or [])]
    tracks = _track_notes(model)
    key = _read_json(pd / "analysis" / "key.json", {}) or {}
    sections = _read_json(pd / "analysis" / "sections.json", []) or []
    review = _read_json(pd / "analysis" / "review_queue.json", {}) or {}
    decisions = _read_json(pd / "analysis" / "review_decisions.json", {}) or {}
    items = review.get("items") or []
    open_count = 0
    by_part: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    for i, it in enumerate(items):
        rid = f"r{i}"
        dec = decisions.get(rid) if isinstance(decisions, dict) else None
        status = (dec or {}).get("decision", "open") if isinstance(dec, dict) else "open"
        if status == "open":
            open_count += 1
        by_part[str(it.get("part"))] = by_part.get(str(it.get("part")), 0) + 1
        by_kind[str(it.get("kind"))] = by_kind.get(str(it.get("kind")), 0) + 1
    audit_doc = _read_json(pd / "analysis" / "audit.json", {}) or {}
    try:
        audit_doc = {k: audit_doc.get(k) for k in ("flags", "drums", "chords", "previews") if k in audit_doc}
    except Exception:
        pass
    p = part if part in ("drums", "bass", "vocal", "chords") else ""
    out = {
        "project": {
            "title": model.get("title"), "revision": model.get("revision", 0),
            "bpm": tempo.get("bpm"), "beats_per_bar": coords.bpb,
            "key": key.get("name"), "sections": sections, "total_bars": coords.total_bars(),
            "tracks": {role: {"track_id": info["track_id"], "name": info["name"],
                              "notes": len(info["notes"])} for role, info in tracks.items()},
            "audio_stems": sorted(p.name for p in (pd / "audio").glob("*")
                                  if p.is_file() and p.suffix.lower() in (".wav", ".flac")),
        },
        "review": {"summary": review.get("summary") or {}, "counts_by_part": by_part,
                   "counts_by_kind": by_kind, "open": open_count, "total": len(items)},
        "active_audit": _active_audit(pd, coords, tracks, beats, part=p,
                                      bar_start=bar_start, bar_end=bar_end),
        "pattern_groups": _pattern_diagnosis(pd, coords, tracks, beats, part=p,
                                             bar_start=bar_start, bar_end=bar_end),
        "coverage": {},
        "audit": audit_doc,
        "untranscribed_stems": _extra_stems(pd, tracks),
        "notes": [
            "coordinates are project beats/bars; active_adjustments before/after remain raw song beats",
            "pattern evidence: negative delta_template_vs_current favours the majority template; for drums "
            "hybrid_notes/recommended_notes keep evidence-supported current notes and adopt only supported template notes",
            "coverage lists stem energy/onsets/detector events not represented by current project notes; "
            "drum missing_onsets carry ranked attribute entries with GM pitch (likely_pitch/likely_key)",
        ],
    }
    cov: dict = {}
    if not p or p in ("bass", "vocal"):
        for role in ("bass", "vocal"):
            if p and p != role:
                continue
            info = tracks.get(role)
            if info:
                cov[role] = _mono_coverage(pd, role, info["notes"], coords, beats,
                                           bar_start=bar_start, bar_end=bar_end)
    if not p or p == "drums":
        info = tracks.get("drums")
        if info:
            cov["drums"] = _drum_coverage(pd, info["notes"], coords, bar_start=bar_start, bar_end=bar_end)
    if not p or p == "chords":
        cov["chords"] = _chord_coverage(pd, coords, bar_start=bar_start, bar_end=bar_end)
    out["coverage"] = cov
    return out
