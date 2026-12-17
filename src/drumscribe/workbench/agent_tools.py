"""ProjectStore mixin: agent-facing diagnosis, counterfactual scoring, stage rerun and batch edits."""
from __future__ import annotations

import json
import time
from pathlib import Path

from .restage import STAGES, run_stage

_AGENT_REPORT_FILES = ("agent_report.json", "agent_report.md")


def _atomic_json_local(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _note_tuple(n: dict) -> tuple:
    return (round(float(n["time"]), 4), round(float(n["duration"]), 4), int(n["pitch"]))


def _apply_ops_in_memory(notes: list[dict], ops: list[dict], cleaner) -> list[dict]:
    """Apply ordered note ops to an in-memory note list (shared by apply_note_edits and score_edit)."""
    if not isinstance(ops, list) or not ops:
        raise ValueError("ops must be a non-empty array")
    if len(ops) > 2000:
        raise ValueError("too many ops (max 2000)")
    current = [cleaner(n) for n in notes]

    def resort():
        nonlocal current
        current = sorted(current, key=lambda n: (n["time"], n["pitch"], n["duration"]))

    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            raise ValueError(f"ops[{i}] must be a JSON object")
        action = op.get("action")
        if action == "replace_range":
            start = op.get("start_beat")
            end = op.get("end_beat")
            if isinstance(start, bool) or not isinstance(start, (int, float)):
                raise ValueError(f"ops[{i}].start_beat must be a number")
            if isinstance(end, bool) or not isinstance(end, (int, float)) or end <= start:
                raise ValueError(f"ops[{i}].end_beat must be greater than start_beat")
            new_notes = op.get("notes")
            if not isinstance(new_notes, list):
                raise ValueError(f"ops[{i}].notes must be an array")
            if len(new_notes) > 2000:
                raise ValueError(f"ops[{i}].notes too large")
            cleaned = [cleaner(n, f"ops[{i}].notes[{j}]") for j, n in enumerate(new_notes)]
            kept = [n for n in current if not (float(start) - 1e-9 <= float(n["time"]) < float(end) - 1e-9)]
            current = kept + cleaned
            resort()
        elif action == "add":
            note = op.get("note")
            if not isinstance(note, dict):
                raise ValueError(f"ops[{i}].note must be a JSON object")
            current.append(cleaner(note, f"ops[{i}].note"))
            resort()
        elif action == "update":
            idx = op.get("index")
            patch = op.get("patch")
            if isinstance(idx, bool) or not isinstance(idx, int):
                raise ValueError(f"ops[{i}].index must be an integer")
            if not (0 <= idx < len(current)):
                raise ValueError(f"ops[{i}].index {idx} out of range (0..{len(current) - 1})")
            if not isinstance(patch, dict) or not patch:
                raise ValueError(f"ops[{i}].patch must be a non-empty JSON object")
            merged = dict(current[idx])
            merged.update(patch)
            current[idx] = cleaner(merged, f"ops[{i}].patch")
            resort()
        elif action == "delete":
            idx = op.get("index")
            if isinstance(idx, bool) or not isinstance(idx, int):
                raise ValueError(f"ops[{i}].index must be an integer")
            if not (0 <= idx < len(current)):
                raise ValueError(f"ops[{i}].index {idx} out of range (0..{len(current) - 1})")
            current.pop(idx)
        else:
            raise ValueError(f"ops[{i}].action must be replace_range|add|update|delete")
    return current


def _report_markdown(report: dict) -> str:
    lines = ["# AI 校正报告", ""]
    summary = report.get("summary")
    if isinstance(summary, str) and summary.strip():
        lines += [summary.strip(), ""]
    for key, title in (("findings", "主要发现"), ("edits", "已做修改"), ("stage_runs", "阶段重跑"),
                       ("decisions", "复核决定"), ("unresolved", "未决/存疑")):
        items = report.get(key)
        if not items:
            continue
        lines.append(f"## {title}")
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict):
                    text = "; ".join(f"{k}: {v}" for k, v in it.items() if v not in (None, "", [], {}))
                    lines.append(f"- {text}")
                else:
                    lines.append(f"- {it}")
        else:
            lines.append(str(items))
        lines.append("")
    if isinstance(report.get("stats"), dict):
        lines += ["## 统计", "```json", json.dumps(report["stats"], ensure_ascii=False, indent=1), "```", ""]
    return "\n".join(lines) + "\n"


class AgentToolsMixin:
    # ------------------------------------------------------------ notes
    def get_notes(self, project_id: str, track_id: str, *, start_beat: float | None = None,
                  end_beat: float | None = None) -> dict:
        model, tr = self._note_track(project_id, track_id)
        notes = tr.get("notes") or []
        if start_beat is not None or end_beat is not None:
            lo = float(start_beat) if start_beat is not None else -1e18
            hi = float(end_beat) if end_beat is not None else 1e18
            notes = [n for n in notes if lo - 1e-9 <= float(n["time"]) < hi - 1e-9]
        return {"project_id": project_id, "track_id": track_id, "role": tr.get("role"),
                "name": tr.get("name"), "revision": model.get("revision", 0),
                "notes": notes, "count": len(notes)}

    def apply_note_edits(self, project_id: str, track_id: str, ops: list[dict]) -> dict:
        with self._lock:
            self._check_editable(project_id)
            _model, tr = self._note_track(project_id, track_id)
            current = [self._clean_note(n) for n in (tr.get("notes") or [])]
            after = _apply_ops_in_memory(current, ops, self._clean_note)

            def mutate(e):
                e.setdefault("notes", {})[track_id] = after

            out = self._mutate_edits(project_id, mutate)
            track = next(t for t in out["tracks"] if t["id"] == track_id)
            return {"project": out, "track": track, "revision": out["revision"],
                    "changed": sum(1 for a, b in zip(current, after) if a != b)
                    or abs(len(current) - len(after)), "count": len(after)}

    # ------------------------------------------------------------ diagnosis / scoring
    def diagnose(self, project_id: str, *, part: str = "", bar_start: int | None = None,
                 bar_end: int | None = None) -> dict:
        from ..transcribe.diagnose import diagnose_project

        with self._lock:
            model = self.load(project_id)
            result = diagnose_project(self.project_dir(project_id), model, part=part,
                                      bar_start=bar_start, bar_end=bar_end)
        if not self.read_only:
            try:
                _atomic_json_local(self.project_dir(project_id) / "analysis" / "agent_diagnosis.json", result)
            except OSError:
                pass
        return result

    def score_edit(self, project_id: str, track_id: str, *, ops: list[dict] | None = None,
                   candidate_notes: list[dict] | None = None, bar_start: int | None = None,
                   bar_end: int | None = None) -> dict:
        from ..transcribe import evidence
        from .rebuild import role_for_track

        model, tr = self._note_track(project_id, track_id)
        role = role_for_track(tr)
        if role not in ("bass", "vocal", "drums"):
            raise ValueError("score_edit supports bass, vocal and drums tracks (chords use review/diagnose)")
        current = [self._clean_note(n) for n in (tr.get("notes") or [])]
        if candidate_notes is not None:
            if not isinstance(candidate_notes, list):
                raise ValueError("candidate_notes must be an array")
            after = [self._clean_note(n, f"candidate_notes[{i}]") for i, n in enumerate(candidate_notes)]
            after.sort(key=lambda n: (n["time"], n["pitch"], n["duration"]))
        elif ops is not None:
            after = _apply_ops_in_memory(current, ops, self._clean_note)
        else:
            after = current
        sc = evidence.score_project_edit(self.project_dir(project_id), role, current, after,
                                         bar_start=bar_start, bar_end=bar_end)
        sc.update({"project_id": project_id, "track_id": track_id, "role": role,
                   "bar_start": bar_start, "bar_end": bar_end,
                   "changed_total_notes": abs(len(after) - len(current)) or
                   sum(1 for a, b in zip(sorted(current, key=_note_tuple), sorted(after, key=_note_tuple)) if a != b)})
        return sc

    # ------------------------------------------------------------ stages
    def list_stages(self) -> dict:
        return {"stages": {k: {"description": v["description"], "role": v["role"],
                               "params": v["params"], "defaults": v["defaults"]} for k, v in STAGES.items()},
                "semantics": "run with dry_run=true first; apply=true replaces that track's notes and sidecars; "
                             "call render afterwards to rebuild MIDI/MusicXML/PDF/previews/DAWproject"}

    def rerun_stage(self, project_id: str, stage: str, *, params: dict | None = None,
                    dry_run: bool = False) -> dict:
        with self._lock:
            self._check_editable(project_id, stage_run=True)
            model = self.load(project_id)
            pdir = self.project_dir(project_id)
            result = run_stage(pdir, model, stage, params, dry_run=dry_run)
            if dry_run:
                return result
            writes = result.pop("sidecar_writes", {}) or {}
            written = []
            for rel, data in writes.items():
                rel_s = str(rel).replace("\\", "/").lstrip("/")
                if not rel_s.startswith("analysis/") or ".." in rel_s.split("/"):
                    raise ValueError(f"refusing to write stage sidecar outside analysis/: {rel_s}")
                target = pdir / rel_s
                target.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(data, str):
                    tmp = target.with_name(target.name + ".tmp")
                    tmp.write_text(data, encoding="utf-8")
                    tmp.replace(target)
                else:
                    _atomic_json_local(target, data)
                written.append(rel_s)
            if result.get("track_id") and result.get("notes_after") is not None and result.get("changed_notes"):
                notes = result["notes_after"]
                if len(notes) <= 5000:
                    res = self.set_notes(project_id, result["track_id"], notes)
                    result["revision"] = res["revision"]
                else:
                    raise ValueError("stage produced more than 5000 notes; refusing to apply")
            else:
                fresh = self.load(project_id, fresh=True)
                result["revision"] = fresh.get("revision", 0)
            # journal
            log_path = pdir / "analysis" / "stage_runs.json"
            try:
                prior = json.loads(log_path.read_text(encoding="utf-8"))
                if not isinstance(prior, list):
                    prior = []
            except (OSError, ValueError):
                prior = []
            entry = {"time": time.time(), "stage": stage, "params": result.get("params"),
                     "dry_run": False, "role": result.get("role"), "track_id": result.get("track_id"),
                     "changed_notes": result.get("changed_notes", 0),
                     "summary": result.get("summary", {}),
                     "evidence": result.get("evidence"), "revision": result.get("revision")}
            prior.append(entry)
            _atomic_json_local(log_path, prior[-100:])
            result["applied"] = True
            result["written_sidecars"] = written
            return result

    # ------------------------------------------------------------ brief / report
    def agent_brief(self, project_id: str) -> dict:
        from ..transcribe.diagnose import diagnose_project

        with self._lock:
            model = self.load(project_id)
            diag = diagnose_project(self.project_dir(project_id), model)
        return {
            "project": diag["project"],
            "review": diag["review"],
            "active_audit_summary": {"checked": diag["active_audit"].get("checked"),
                                      "status_counts": diag["active_audit"].get("status_counts"),
                                      "flagged": diag["active_audit"].get("flagged")},
            "pattern_group_count": len(diag["pattern_groups"]),
            "coverage_headline": {
                role: ({"gaps": len(v.get("gaps", [])),
                        "unmatched_detections": len(v.get("unmatched_detections", []))}
                       if role in ("bass", "vocal") else
                       {"missing_onsets": len(v.get("missing_onsets", []))}
                       if role == "drums" else {"low_confidence": len(v.get("low_confidence", []))})
                for role, v in diag["coverage"].items()
            },
            "untranscribed_stems": diag["untranscribed_stems"],
            "stages": self.list_stages()["stages"],
            "workflow": [
                "diagnose(project_id) → audit review/active edits, pattern groups, coverage",
                "score_edit(project_id, track_id, ops=[...]) to counterfactually verify candidate edits",
                "apply_note_edits or rerun_stage(dry_run=true) then rerun_stage(dry_run=false)",
                "render(project_id) then inspect_audio; finish_agent_session(project_id, report)",
            ],
        }

    def finish_agent_session(self, project_id: str, report: dict) -> dict:
        if not isinstance(report, dict):
            raise ValueError("report must be a JSON object")
        with self._lock:
            self.project_dir(project_id)
            if self.read_only:
                raise ValueError("read-only mode")
            pdir = self.project_dir(project_id)
            payload = dict(report)
            payload["updated"] = time.time()
            _atomic_json_local(pdir / "analysis" / "agent_report.json", payload)
            md = _report_markdown(payload)
            tmp = pdir / "analysis" / "agent_report.md.tmp"
            tmp.write_text(md, encoding="utf-8")
            tmp.replace(pdir / "analysis" / "agent_report.md")
            # also refresh the agent job record with a pointer to the report
            return {"ok": True, "files": ["analysis/agent_report.json", "analysis/agent_report.md"],
                    "summary": payload.get("summary", "")}
