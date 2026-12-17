"""Stdlib HTTP client for the drumscribe workbench API (used by Python scripts and the CLI)."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


class WorkbenchError(RuntimeError):
    def __init__(self, status: int, detail: str):
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status
        self.detail = detail


class WorkbenchClient:
    def __init__(self, base_url: str | None = None, *, timeout: float = 120.0, token: str | None = None):
        self.base_url = (base_url or os.environ.get("DRUMSCRIBE_WORKBENCH_URL")
                         or "http://127.0.0.1:8768").rstrip("/")
        self.timeout = float(timeout)
        self.token = token if token is not None else os.environ.get("DRUMSCRIBE_AGENT_TOKEN")

    # ------------------------------------------------------------ transport
    def _url(self, path: str, query: dict | None = None) -> str:
        url = self.base_url + (path if path.startswith("/") else "/" + path)
        if query:
            clean = {k: v for k, v in query.items() if v not in (None, "")}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        return url

    def _request(self, method: str, path: str, *, body: bytes | None = None, json_body: Any = None,
                 query: dict | None = None, raw: bool = False, timeout: float | None = None):
        headers = {}
        if self.token:
            headers["X-Drumscribe-Token"] = self.token
        data = body
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self._url(path, query), data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                payload = r.read()
                if raw:
                    return payload
                if not payload:
                    return None
                ctype = r.headers.get("Content-Type", "")
                if "json" in ctype:
                    return json.loads(payload.decode("utf-8"))
                return payload.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read().decode("utf-8")).get("detail", e.reason)
            except Exception:
                detail = e.reason
            raise WorkbenchError(e.code, str(detail)) from None
        except urllib.error.URLError as e:
            raise WorkbenchError(0, f"无法连接 workbench（{self.base_url}）：{e.reason}") from None

    # ------------------------------------------------------------ API
    def guide(self) -> dict:
        return self._request("GET", "/api/guide")

    def health(self) -> dict:
        return self._request("GET", "/api/health")

    def projects(self) -> dict:
        return self._request("GET", "/api/projects")

    def project(self, project_id: str) -> dict:
        return self._request("GET", f"/api/projects/{urllib.parse.quote(project_id, safe='')}")

    def create_project(self, audio_path: str | Path, title: str | None = None,
                       options: dict | None = None) -> dict:
        body: dict[str, Any] = {"audio_path": str(Path(audio_path).expanduser())}
        if title:
            body["title"] = title
        if options:
            body["options"] = options
        return self._request("POST", "/api/projects", json_body=body)

    def upload(self, file_path: str | Path, title: str | None = None,
               options: dict | None = None) -> dict:
        p = Path(file_path).expanduser()
        data = p.read_bytes()
        q: dict[str, Any] = {"filename": p.name}
        if title:
            q["title"] = title
        if options:
            q["options"] = json.dumps(options, ensure_ascii=False)
        return self._request("POST", "/api/projects/upload", body=data, query=q, timeout=max(self.timeout, 600))

    def import_dawproject(self, file_path: str | Path, title: str | None = None) -> dict:
        p = Path(file_path).expanduser()
        q = {"filename": p.name}
        if title:
            q["title"] = title
        return self._request("POST", "/api/projects/import", body=p.read_bytes(), query=q, timeout=max(self.timeout, 300))

    def update_project(self, project_id: str, *, title: str | None = None, artist: str | None = None) -> dict:
        body: dict[str, Any] = {}
        if title is not None:
            body["title"] = title
        if artist is not None:
            body["artist"] = artist
        return self._request("PATCH", f"/api/projects/{urllib.parse.quote(project_id, safe='')}", json_body=body)

    def delete_project(self, project_id: str) -> dict:
        return self._request("DELETE", f"/api/projects/{urllib.parse.quote(project_id, safe='')}")

    def download_dawproject(self, project_id: str, dest: str | Path | None = None) -> Path:
        pid = urllib.parse.quote(project_id, safe="")
        data = self._request("GET", f"/api/projects/{pid}/dawproject", raw=True, timeout=max(self.timeout, 600))
        out = Path(dest).expanduser() if dest else Path.cwd() / f"{project_id}.dawproject"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        return out

    def download_file(self, project_id: str, rel: str, dest: str | Path | None = None) -> Path:
        pid = urllib.parse.quote(project_id, safe="")
        rp = urllib.parse.quote(str(rel).replace("\\", "/").lstrip("/"), safe="/")
        data = self._request("GET", f"/api/projects/{pid}/file/{rp}", raw=True, timeout=max(self.timeout, 600))
        out = Path(dest).expanduser() if dest else Path.cwd() / Path(rel).name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        return out

    def audio_bytes(self, project_id: str, audio_path: str) -> bytes:
        pid = urllib.parse.quote(project_id, safe="")
        rel = urllib.parse.quote(str(audio_path).replace("\\", "/").lstrip("/"), safe="/")
        return self._request("GET", f"/api/projects/{pid}/audio/{rel}", raw=True, timeout=max(self.timeout, 600))

    def peaks(self, project_id: str, audio_path: str, columns: int = 1200) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        rel = urllib.parse.quote(str(audio_path).replace("\\", "/").lstrip("/"), safe="/")
        return self._request("GET", f"/api/projects/{pid}/peaks/{rel}", query={"columns": columns})

    def inspect_audio(self, project_id: str, audio_path: str, *, start_seconds: float | None = None,
                      end_seconds: float | None = None, segment_seconds: float = 1.0) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        rel = urllib.parse.quote(str(audio_path).replace("\\", "/").lstrip("/"), safe="/")
        return self._request("GET", f"/api/projects/{pid}/inspect/{rel}",
                             query={"start_seconds": start_seconds, "end_seconds": end_seconds,
                                    "segment_seconds": segment_seconds})

    def audition_bytes(self, project_id: str, audio_path: str, *, start_seconds: float | None = None,
                       end_seconds: float | None = None) -> bytes:
        pid = urllib.parse.quote(project_id, safe="")
        rel = urllib.parse.quote(str(audio_path).replace("\\", "/").lstrip("/"), safe="/")
        return self._request("GET", f"/api/projects/{pid}/audition/{rel}", raw=True,
                             query={"start_seconds": start_seconds, "end_seconds": end_seconds})

    # ------------------------------------------------------------ track / note edits + render
    def tracks(self, project_id: str) -> dict:
        return self._request("GET", f"/api/projects/{urllib.parse.quote(project_id, safe='')}/tracks")

    def update_track(self, project_id: str, track_id: str, **patch) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        tid = urllib.parse.quote(track_id, safe="")
        return self._request("PATCH", f"/api/projects/{pid}/tracks/{tid}", json_body=patch)

    def set_notes(self, project_id: str, track_id: str, notes: list[dict]) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        tid = urllib.parse.quote(track_id, safe="")
        return self._request("PUT", f"/api/projects/{pid}/tracks/{tid}/notes", json_body={"notes": notes})

    def add_note(self, project_id: str, track_id: str, note: dict) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        tid = urllib.parse.quote(track_id, safe="")
        return self._request("POST", f"/api/projects/{pid}/tracks/{tid}/notes", json_body=note)

    def update_note(self, project_id: str, track_id: str, index: int, **patch) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        tid = urllib.parse.quote(track_id, safe="")
        return self._request("PATCH", f"/api/projects/{pid}/tracks/{tid}/notes/{index}", json_body=patch)

    def delete_note(self, project_id: str, track_id: str, index: int) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        tid = urllib.parse.quote(track_id, safe="")
        return self._request("DELETE", f"/api/projects/{pid}/tracks/{tid}/notes/{index}")

    def transform_notes(self, project_id: str, track_id: str, operation: dict) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        tid = urllib.parse.quote(track_id, safe="")
        return self._request("POST", f"/api/projects/{pid}/tracks/{tid}/notes/transform", json_body=operation)

    def get_notes(self, project_id: str, track_id: str, *, start_beat: float | None = None,
                  end_beat: float | None = None) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        tid = urllib.parse.quote(track_id, safe="")
        return self._request("GET", f"/api/projects/{pid}/tracks/{tid}/notes",
                             query={"start_beat": start_beat, "end_beat": end_beat})

    def apply_note_edits(self, project_id: str, track_id: str, ops: list[dict]) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        tid = urllib.parse.quote(track_id, safe="")
        return self._request("POST", f"/api/projects/{pid}/tracks/{tid}/notes/ops", json_body={"ops": ops})

    def diagnose(self, project_id: str, *, part: str = "", bar_start: int | None = None,
                 bar_end: int | None = None) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        return self._request("GET", f"/api/projects/{pid}/diagnose",
                             query={"part": part, "bar_start": bar_start, "bar_end": bar_end},
                             timeout=max(self.timeout, 600))

    def score_edit(self, project_id: str, track_id: str, *, ops: list[dict] | None = None,
                   candidate_notes: list[dict] | None = None, bar_start: int | None = None,
                   bar_end: int | None = None) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        body: dict[str, Any] = {"track_id": track_id}
        if ops is not None:
            body["ops"] = ops
        if candidate_notes is not None:
            body["candidate_notes"] = candidate_notes
        if bar_start is not None:
            body["bar_start"] = bar_start
        if bar_end is not None:
            body["bar_end"] = bar_end
        return self._request("POST", f"/api/projects/{pid}/score", json_body=body,
                             timeout=max(self.timeout, 600))

    def brief(self, project_id: str) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        return self._request("GET", f"/api/projects/{pid}/brief")

    def stages(self, project_id: str) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        return self._request("GET", f"/api/projects/{pid}/stages")

    def rerun_stage(self, project_id: str, stage: str, *, params: dict | None = None,
                    dry_run: bool = False) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        st = urllib.parse.quote(stage, safe="")
        body: dict[str, Any] = {"dry_run": dry_run}
        if params is not None:
            body["params"] = params
        return self._request("POST", f"/api/projects/{pid}/stages/{st}/run", json_body=body,
                             timeout=max(self.timeout, 1200))

    def start_agent(self, project_id: str) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        return self._request("POST", f"/api/projects/{pid}/agent", json_body={})

    def submit_agent_report(self, project_id: str, report: dict) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        return self._request("POST", f"/api/projects/{pid}/agent/report", json_body=report)

    def restore_agent(self, project_id: str, job_id: str) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        return self._request("POST", f"/api/projects/{pid}/agent/restore", json_body={"job_id": job_id})

    def render(self, project_id: str, targets: list[str] | None = None,
               track_ids: list[str] | None = None) -> dict:
        body: dict[str, Any] = {}
        if targets is not None:
            body["targets"] = targets
        if track_ids is not None:
            body["track_ids"] = track_ids
        return self._request("POST", f"/api/projects/{urllib.parse.quote(project_id, safe='')}/render",
                             json_body=body, timeout=max(self.timeout, 900))

    def review_decisions(self, project_id: str, decisions: list[dict]) -> dict:
        return self._request("POST", f"/api/projects/{urllib.parse.quote(project_id, safe='')}/review/decisions",
                             json_body={"decisions": decisions})

    def job_log(self, job_id: str) -> str:
        return self._request("GET", f"/api/jobs/{urllib.parse.quote(job_id)}/log")

    def jobs(self) -> dict:
        return self._request("GET", "/api/jobs")

    def job(self, job_id: str) -> dict:
        return self._request("GET", f"/api/jobs/{urllib.parse.quote(job_id)}")

    def cancel_job(self, job_id: str) -> dict:
        return self._request("POST", f"/api/jobs/{urllib.parse.quote(job_id)}/cancel")

    def wait_job(self, job_id: str, timeout: float = 0.0, poll: float = 1.0) -> dict:
        deadline = time.time() + timeout if timeout and timeout > 0 else None
        while True:
            j = self.job(job_id)
            if j.get("status") in ("done", "failed", "cancelled"):
                return j
            if deadline and time.time() > deadline:
                raise TimeoutError(f"job {job_id} still {j.get('status')} after {timeout}s")
            time.sleep(poll)

    def wait_project_ready(self, project_id: str, timeout: float = 0.0, poll: float = 1.0) -> dict:
        """Wait while the project's latest job is queued/running, then return the parsed project."""
        deadline = time.time() + timeout if timeout and timeout > 0 else None
        while True:
            ps = self.projects()
            summary = next((p for p in ps.get("projects", []) if p.get("id") == project_id), None)
            job = None
            if summary and summary.get("job_id"):
                job = self.job(summary["job_id"])
            if job is None or job.get("status") not in ("queued", "running"):
                if job and job.get("status") == "failed":
                    raise WorkbenchError(500, job.get("error") or "transcription failed")
                return self.project(project_id)
            if deadline and time.time() > deadline:
                raise TimeoutError(f"project {project_id} still {job.get('status')} after {timeout}s")
            time.sleep(poll)

    def retranscribe(self, project_id: str, options: dict | None = None) -> dict:
        body = {"options": options} if options is not None else {}
        return self._request("POST", f"/api/projects/{urllib.parse.quote(project_id, safe='')}/retranscribe",
                             json_body=body)

    def review(self, project_id: str, *, part: str = "", kind: str = "", severity: str = "",
               limit: int = 500) -> dict:
        return self._request("GET", f"/api/projects/{urllib.parse.quote(project_id, safe='')}/review",
                             query={"part": part, "kind": kind, "severity": severity, "limit": limit})

    def analysis(self, project_id: str, name: str | None = None) -> dict:
        pid = urllib.parse.quote(project_id, safe="")
        if not name:
            return self._request("GET", f"/api/projects/{pid}/analysis")
        return self._request("GET", f"/api/projects/{pid}/analysis/{urllib.parse.quote(name)}")

    def artifacts(self, project_id: str) -> dict:
        return self._request("GET", f"/api/projects/{urllib.parse.quote(project_id, safe='')}/artifacts")

    def audio_url(self, project_id: str, audio_path: str) -> str:
        pid = urllib.parse.quote(project_id, safe="")
        rel = urllib.parse.quote(str(audio_path).replace("\\", "/").lstrip("/"), safe="/")
        return self._url(f"/api/projects/{pid}/audio/{rel}")

    def dawproject_url(self, project_id: str) -> str:
        return self._url(f"/api/projects/{urllib.parse.quote(project_id, safe='')}/dawproject")
