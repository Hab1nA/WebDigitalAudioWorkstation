"""ProjectStore mixin: validated track/note editing, review decisions and selective render."""
from __future__ import annotations

import copy
import json
import math
import time


def _atomic_json_local(path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


class EditMixin:
    def _mutate_edits(self, project_id: str, fn) -> dict:
        with self._lock:
            self._check_editable(project_id)
            cur = self._edits(project_id)
            new = copy.deepcopy(cur)
            fn(new)
            new["revision"] = int(cur.get("revision") or 0) + 1
            new["updated"] = time.time()
            _atomic_json_local(self.project_dir(project_id) / "edits.json", new)
        return self.load(project_id)

    @staticmethod
    def _clean_note(raw, idx: int = 0) -> dict:
        if not isinstance(raw, dict):
            raise ValueError(f"note[{idx}] must be a JSON object")
        allowed = {"time", "duration", "pitch", "velocity", "channel", "id"}
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise ValueError(f"note[{idx}] has unknown field(s): {', '.join(unknown)}")
        for key in ("time", "duration", "pitch"):
            if key not in raw:
                raise ValueError(f"note[{idx}] is missing '{key}'")
        time_v, dur_v, pitch_v = raw["time"], raw["duration"], raw["pitch"]
        if isinstance(time_v, bool) or not isinstance(time_v, (int, float)) or not math.isfinite(time_v) or time_v < 0:
            raise ValueError(f"note[{idx}].time must be a number >= 0")
        if isinstance(dur_v, bool) or not isinstance(dur_v, (int, float)) or not math.isfinite(dur_v) or not (0 < dur_v <= 4096):
            raise ValueError(f"note[{idx}].duration must be a number in (0, 4096]")
        if isinstance(pitch_v, bool) or not isinstance(pitch_v, (int, float)) or not math.isfinite(pitch_v) or float(pitch_v) != int(pitch_v):
            raise ValueError(f"note[{idx}].pitch must be an integer MIDI note")
        if not (0 <= int(pitch_v) <= 127):
            raise ValueError(f"note[{idx}].pitch must be 0..127")
        vel = raw.get("velocity", 90)
        if isinstance(vel, bool) or not isinstance(vel, (int, float)) or not math.isfinite(vel) or not (0 <= vel <= 127):
            raise ValueError(f"note[{idx}].velocity must be a number in 0..127")
        ch = raw.get("channel", 0)
        if isinstance(ch, bool) or not isinstance(ch, (int, float)) or not math.isfinite(ch) or int(ch) != ch or not (0 <= int(ch) <= 15):
            raise ValueError(f"note[{idx}].channel must be an integer 0..15")
        return {"time": round(float(time_v), 6), "duration": round(float(dur_v), 6), "pitch": int(pitch_v),
                "velocity": round(float(vel), 1), "channel": int(ch)}

    @staticmethod
    def _sorted_notes(notes: list[dict]) -> list[dict]:
        return sorted(notes, key=lambda n: (n["time"], n["pitch"], n["duration"]))

    def _note_track(self, project_id: str, track_id: str) -> tuple[dict, dict]:
        model = self.load(project_id)
        tr = next((t for t in model["tracks"] if t["id"] == track_id), None)
        if tr is None:
            raise KeyError(track_id)
        if tr["kind"] != "notes":
            raise ValueError("only MIDI/note tracks have editable notes")
        return model, tr

    def update_track(self, project_id: str, track_id: str, patch: dict) -> dict:
        if not isinstance(patch, dict) or not patch:
            raise ValueError("track patch must be a non-empty JSON object")
        unknown = sorted(set(patch) - {"name", "volume", "pan", "mute", "color"})
        if unknown:
            raise ValueError(f"unknown track field(s): {', '.join(unknown)}")
        clean: dict = {}
        if "name" in patch:
            if not isinstance(patch["name"], str):
                raise ValueError("track.name must be a string")
            nm = " ".join(patch["name"].split())
            if not nm or len(nm) > 200:
                raise ValueError("track.name must be 1..200 characters")
            clean["name"] = nm
        if "volume" in patch:
            v = patch["volume"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not (0 <= v <= 2):
                raise ValueError("track.volume must be a number in 0..2")
            clean["volume"] = round(float(v), 4)
        if "pan" in patch:
            v = patch["pan"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not (0 <= v <= 1):
                raise ValueError("track.pan must be a number in 0..1")
            clean["pan"] = round(float(v), 4)
        if "mute" in patch:
            if not isinstance(patch["mute"], bool):
                raise ValueError("track.mute must be a boolean")
            clean["mute"] = patch["mute"]
        if "color" in patch:
            if patch["color"] is not None and (not isinstance(patch["color"], str) or len(patch["color"]) > 32):
                raise ValueError("track.color must be a short string or null")
            clean["color"] = patch["color"]
        with self._lock:
            model = self.load(project_id)
            track_before = next((t for t in model["tracks"] if t["id"] == track_id), None)
            if track_before is None:
                raise KeyError(track_id)
            if "name" in clean and track_before.get("kind") == "notes":
                role = track_before.get("role")
                if not role:
                    from .rebuild import role_for_track
                    role = role_for_track(track_before)
                if role:
                    clean["role"] = role

            def mutate(e):
                e.setdefault("tracks", {}).setdefault(track_id, {}).update(clean)

            out = self._mutate_edits(project_id, mutate)
            track = next(t for t in out["tracks"] if t["id"] == track_id)
            return {"project": out, "track": track, "revision": out["revision"]}

    def set_notes(self, project_id: str, track_id: str, notes: list) -> dict:
        if not isinstance(notes, list):
            raise ValueError("notes must be a JSON array")
        if len(notes) > 5000:
            raise ValueError("too many notes (max 5000)")
        cleaned = self._sorted_notes([self._clean_note(n, i) for i, n in enumerate(notes)])
        with self._lock:
            self._note_track(project_id, track_id)

            def mutate(e):
                e.setdefault("notes", {})[track_id] = cleaned

            out = self._mutate_edits(project_id, mutate)
            track = next(t for t in out["tracks"] if t["id"] == track_id)
            return {"project": out, "track": track, "revision": out["revision"]}

    def add_note(self, project_id: str, track_id: str, note: dict) -> dict:
        clean = self._clean_note(note)
        with self._lock:
            _model, tr = self._note_track(project_id, track_id)
            current = [self._clean_note(n) for n in (tr.get("notes") or [])]
            current.append(clean)
            current = self._sorted_notes(current)

            def mutate(e):
                e.setdefault("notes", {})[track_id] = current

            out = self._mutate_edits(project_id, mutate)
            track = next(t for t in out["tracks"] if t["id"] == track_id)
            idx = next((i for i, n in enumerate(track["notes"]) if all(n.get(k) == clean[k] for k in clean)), len(track["notes"]) - 1)
            return {"project": out, "track": track, "note": track["notes"][idx], "index": idx, "revision": out["revision"]}

    def update_note(self, project_id: str, track_id: str, index: int, patch: dict) -> dict:
        if not isinstance(patch, dict) or not patch:
            raise ValueError("note patch must be a non-empty JSON object")
        unknown = sorted(set(patch) - {"time", "duration", "pitch", "velocity", "channel"})
        if unknown:
            raise ValueError(f"unknown note field(s): {', '.join(unknown)}")
        with self._lock:
            _model, tr = self._note_track(project_id, track_id)
            notes = tr.get("notes") or []
            if not (0 <= index < len(notes)):
                raise KeyError(f"note index {index} out of range (0..{len(notes) - 1})")
            merged = {k: notes[index][k] for k in ("time", "duration", "pitch", "velocity", "channel") if k in notes[index]}
            merged.update(patch)
            clean = self._clean_note(merged)
            current = [self._clean_note(n) for i, n in enumerate(notes) if i != index]
            current.append(clean)
            current = self._sorted_notes(current)

            def mutate(e):
                e.setdefault("notes", {})[track_id] = current

            out = self._mutate_edits(project_id, mutate)
            track = next(t for t in out["tracks"] if t["id"] == track_id)
            idx = next((i for i, n in enumerate(track["notes"]) if all(n.get(k) == clean[k] for k in clean)), len(track["notes"]) - 1)
            return {"project": out, "track": track, "note": track["notes"][idx], "index": idx, "revision": out["revision"]}

    def delete_note(self, project_id: str, track_id: str, index: int) -> dict:
        with self._lock:
            _model, tr = self._note_track(project_id, track_id)
            notes = tr.get("notes") or []
            if not (0 <= index < len(notes)):
                raise KeyError(f"note index {index} out of range (0..{len(notes) - 1})")
            deleted = notes[index]
            current = self._sorted_notes([self._clean_note(n) for i, n in enumerate(notes) if i != index])

            def mutate(e):
                e.setdefault("notes", {})[track_id] = current

            out = self._mutate_edits(project_id, mutate)
            track = next(t for t in out["tracks"] if t["id"] == track_id)
            return {"project": out, "track": track, "deleted": deleted, "revision": out["revision"]}

    def transform_notes(self, project_id: str, track_id: str, op: dict) -> dict:
        """Apply one range-based note edit atomically (start_beat inclusive, end_beat exclusive)."""
        allowed = {"action", "start_beat", "end_beat", "semitones", "delta_beats", "factor", "offset",
                   "grid_beats", "strength"}
        actions = {
            "transpose": {"semitones"},
            "shift_time": {"delta_beats"},
            "scale_velocity": {"factor", "offset"},
            "quantize": {"grid_beats", "strength"},
            "delete_range": set(),
        }
        if not isinstance(op, dict) or not op:
            raise ValueError("note transform must be a non-empty JSON object")
        unknown = sorted(set(op) - allowed)
        if unknown:
            raise ValueError(f"unknown note transform field(s): {', '.join(unknown)}")
        action = op.get("action")
        if action not in actions:
            raise ValueError("note transform action must be transpose|shift_time|scale_velocity|quantize|delete_range")
        extra = sorted(k for k in set(op) - {"action", "start_beat", "end_beat"} - actions[action]
                       if op[k] is not None)
        if extra:
            raise ValueError(f"{action} does not accept: {', '.join(extra)}")

        def number(key, *, required=False, default=None, low=None, high=None, integer=False):
            if key not in op or op[key] is None:
                if required:
                    raise ValueError(f"{action} requires '{key}'")
                return default
            v = op[key]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError(f"'{key}' must be a finite number")
            if integer and float(v) != int(v):
                raise ValueError(f"'{key}' must be an integer")
            v = int(v) if integer else float(v)
            if (low is not None and v < low) or (high is not None and v > high):
                raise ValueError(f"'{key}' must be in {low}..{high}")
            return v

        start = number("start_beat", low=0)
        end = number("end_beat")
        if end is not None and end <= (start if start is not None else 0.0):
            raise ValueError("end_beat must be greater than start_beat")
        if action == "delete_range" and start is None and end is None:
            raise ValueError("delete_range requires start_beat and/or end_beat")
        if action == "transpose":
            semitones = number("semitones", required=True, low=-127, high=127, integer=True)
        elif action == "shift_time":
            delta = number("delta_beats", required=True, low=-4096, high=4096)
        elif action == "scale_velocity":
            factor = number("factor", low=0, high=4)
            offset = number("offset", low=-127, high=127)
            if factor is None and offset is None:
                raise ValueError("scale_velocity requires 'factor' and/or 'offset'")
            factor = 1.0 if factor is None else factor
            offset = 0.0 if offset is None else offset
        elif action == "quantize":
            grid = number("grid_beats", required=True, high=64)
            if grid <= 0:
                raise ValueError("grid_beats must be > 0")
            strength = number("strength", default=1.0, low=0, high=1)

        with self._lock:
            _model, tr = self._note_track(project_id, track_id)
            current = [self._clean_note(n) for n in (tr.get("notes") or [])]
            out_notes: list[dict] = []
            changed = 0
            for n in current:
                hit = (start is None or n["time"] >= start) and (end is None or n["time"] < end)
                if not hit:
                    out_notes.append(n)
                    continue
                if action == "delete_range":
                    changed += 1
                    continue
                u = dict(n)
                if action == "transpose":
                    u["pitch"] = max(0, min(127, int(n["pitch"]) + semitones))
                elif action == "shift_time":
                    nt = n["time"] + delta
                    if nt < 0:
                        raise ValueError("shift_time produced a negative note start beat")
                    u["time"] = round(nt, 6)
                elif action == "scale_velocity":
                    u["velocity"] = round(max(0.0, min(127.0, n["velocity"] * factor + offset)), 1)
                elif action == "quantize":
                    target = math.floor(n["time"] / grid + 0.5) * grid
                    u["time"] = round(max(0.0, n["time"] + (target - n["time"]) * strength), 6)
                clean = self._clean_note(u)
                changed += int(clean != n)
                out_notes.append(clean)

            if changed == 0:
                model = self.load(project_id)
                track = next(t for t in model["tracks"] if t["id"] == track_id)
                return {"project": model, "track": track, "changed": 0, "revision": model["revision"]}

            def mutate(e):
                e.setdefault("notes", {})[track_id] = self._sorted_notes(out_notes)

            out = self._mutate_edits(project_id, mutate)
            track = next(t for t in out["tracks"] if t["id"] == track_id)
            return {"project": out, "track": track, "changed": changed, "revision": out["revision"]}

    def render(self, project_id: str, targets: list[str] | None = None, track_ids: list[str] | None = None) -> dict:
        from . import rebuild as rebuild_mod

        with self._lock:
            self._check_editable(project_id)
            daw = self.dawproject_path(project_id)
            if daw is None:
                raise KeyError(project_id)
            model = self.load(project_id)
            edits = self._edits(project_id)
            if isinstance(targets, str):
                targets = [targets]
            elif targets is not None and (not isinstance(targets, list) or not all(isinstance(x, str) for x in targets)):
                raise ValueError("targets must be an array of strings")
            if track_ids is not None and (not isinstance(track_ids, list) or not all(isinstance(x, str) for x in track_ids)):
                raise ValueError("track_ids must be an array of strings")
            prev_state = self._render_state(project_id)
            result = rebuild_mod.rebuild(self.project_dir(project_id), daw, model, edits,
                                         targets=targets, track_ids=track_ids)
            complete = set(rebuild_mod.DEFAULT_TARGETS).issubset(set(result["targets"]))
            state = {"revision": model["revision"] if complete else int(prev_state.get("revision") or 0),
                     "partial": not complete,
                     "rebuilt": result["rebuilt"], "warnings": result["warnings"],
                     "stale": result["stale"], "targets": result["targets"], "updated": time.time()}
            _atomic_json_local(self.project_dir(project_id) / "render_state.json", state)
        fresh = self.load(project_id, fresh=True)
        return {"revision": fresh["revision"], "rebuilt": result["rebuilt"], "warnings": result["warnings"],
                "stale": result["stale"], "render_state": state, "project": fresh}

    def review(self, project_id: str, part: str = "", kind: str = "", severity: str = "",
               limit: int = 500) -> dict:
        from ..project import beat_to_seconds
        from .store import _read_json

        data = _read_json(self.project_dir(project_id) / "analysis" / "review_queue.json", {}) or {}
        items = data.get("items") or []
        summary = data.get("summary") or {}
        decisions = _read_json(self.project_dir(project_id) / "analysis" / "review_decisions.json", {}) or {}
        if not isinstance(decisions, dict):
            decisions = {}
        model = None
        try:
            model = self.load(project_id)
        except Exception:
            pass
        base_sec = 0.0
        if model:
            for t in model["tracks"]:
                if t["kind"] == "audio" and not t.get("is_preview") and t["clips"]:
                    base_sec = beat_to_seconds(model["tempo_points"], float(t["clips"][0]["start_beat"]))
                    break
        out = []
        for idx, it in enumerate(items):
            if part and it.get("part") != part:
                continue
            if kind and it.get("kind") != kind:
                continue
            if severity and it.get("severity") != severity:
                continue
            item = dict(it)
            rid = f"r{idx}"
            item["id"] = rid
            if isinstance(item.get("time_s"), (int, float)):
                item["project_time_s"] = round(base_sec + float(item["time_s"]), 3)
            dec = decisions.get(rid)
            item["decision"] = (dec or {}).get("decision", "open") if isinstance(dec, dict) else "open"
            if isinstance(dec, dict):
                if dec.get("note"):
                    item["note"] = dec["note"]
                if dec.get("source"):
                    item["decided_by"] = dec["source"]
            item["actionable"] = False
            out.append(item)
        total = len(out)
        if limit and len(out) > limit:
            out = out[:limit]
        return {"summary": summary, "total": total, "items": out}

    def review_decide(self, project_id: str, decisions: list[dict]) -> dict:
        from .store import _read_json

        if not isinstance(decisions, list) or not decisions:
            raise ValueError("decisions must be a non-empty array")
        with self._lock:
            self._check_editable(project_id)
            data = _read_json(self.project_dir(project_id) / "analysis" / "review_queue.json", {}) or {}
            items = data.get("items") or []
            path = self.project_dir(project_id) / "analysis" / "review_decisions.json"
            current = _read_json(path, {}) or {}
            if not isinstance(current, dict):
                current = {}
            accepted = rejected = 0
            for i, d in enumerate(decisions):
                if not isinstance(d, dict):
                    raise ValueError(f"decisions[{i}] must be a JSON object")
                rid = d.get("id")
                decision = d.get("decision")
                if not isinstance(rid, str) or not rid.startswith("r") or not rid[1:].isdigit():
                    raise ValueError(f"decisions[{i}].id must be like 'r0'")
                idx = int(rid[1:])
                if not (0 <= idx < len(items)):
                    raise KeyError(rid)
                if decision not in ("accepted", "rejected", "open"):
                    raise ValueError(f"decisions[{i}].decision must be accepted|rejected|open")
                entry = {"decision": decision, "updated": time.time()}
                for key in ("note", "reason", "source"):
                    val = d.get(key)
                    if val is not None:
                        if not isinstance(val, str) or len(val) > 500:
                            raise ValueError(f"decisions[{i}].{key} must be a string (max 500 chars)")
                        if val.strip():
                            entry[key] = val.strip()
                current[rid] = entry
                if decision == "accepted":
                    accepted += 1
                elif decision == "rejected":
                    rejected += 1
            _atomic_json_local(path, current)
        return {"accepted": accepted, "rejected": rejected, "decisions": current}
