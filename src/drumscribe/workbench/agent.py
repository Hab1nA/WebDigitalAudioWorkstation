"""AI review-agent runtime: launch a headless ZCode CLI session against the workbench MCP server.

Configuration is intentionally credential-free in the repository: the child process reuses
the user's existing ZCode login/model configuration.  Local command overrides live in
``<checkout>/agent.local.json`` (gitignored) or the ``DRUMSCRIBE_AGENT_CMD`` env var.

Example ``agent.local.json``::

    {"command": ["<path-to>ZCode.exe", "<path-to>/resources/glm/zcode.cjs",
                 "--cwd", "{cwd}", "--mode", "yolo", "--no-color", "--prompt", "{prompt_text}"],
     "env": {"ELECTRON_RUN_AS_NODE": "1"},
     "timeout_seconds": 1800, "max_stage_runs": 20, "max_write_calls": 200,
     "base_url": "http://127.0.0.1:8768"}

Placeholders: ``{prompt_file}``, ``{prompt_text}``, ``{cwd}``, ``{project_id}``.
If the command has no prompt placeholder, the prompt file path is appended as the last argument.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from ..core import paths as core_paths
from .store import _terminate_process

_PROMPT_PATH = Path(__file__).with_name("prompts") / "agent_review.md"
MONITOR_INTERVAL = 3.0
HEARTBEAT_SECONDS = 30.0


def _parse_command(raw) -> list[str] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        if s.startswith("["):
            try:
                data = json.loads(s)
                if isinstance(data, list) and all(isinstance(x, str) for x in data):
                    return data
            except ValueError:
                pass
        return shlex.split(s, posix=(os.name != "nt"))
    if isinstance(raw, list) and all(isinstance(x, str) for x in raw):
        return list(raw)
    return None


def load_agent_config() -> dict:
    cfg: dict = {}
    local = core_paths.CHECKOUT / "agent.local.json"
    if local.is_file():
        try:
            data = json.loads(local.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update(data)
        except (OSError, ValueError):
            pass
    env_cmd = _parse_command(os.environ.get("DRUMSCRIBE_AGENT_CMD"))
    if env_cmd:
        cfg["command"] = env_cmd
    cmd = _parse_command(cfg.get("command"))
    if not cmd:
        which = shutil.which("zcode")
        if which:
            cmd = [which, "--prompt", "{prompt_file}"]
    if cmd and isinstance(cfg.get("args"), list):
        cmd = cmd + [str(x) for x in cfg["args"]]
    cfg["command"] = cmd
    cfg.setdefault("timeout_seconds", 1800)
    cfg.setdefault("max_stage_runs", 20)
    cfg.setdefault("max_write_calls", 200)
    cfg.setdefault("base_url", os.environ.get("DRUMSCRIBE_WORKBENCH_URL") or "http://127.0.0.1:8768")
    return cfg


def agent_limits(cfg: dict | None = None) -> dict:
    c = cfg or load_agent_config()
    return {"max_stage_runs": int(c.get("max_stage_runs", 20)),
            "max_write_calls": int(c.get("max_write_calls", 200)),
            "timeout_seconds": int(c.get("timeout_seconds", 1800))}


def create_agent_backup(project_dir: Path, job_id: str) -> Path:
    """Copy mutable project state before an agent session so it can be rolled back."""
    pdir = Path(project_dir)
    dest = pdir / ".agent_runs" / job_id / "backup"
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("edits.json", "render_state.json", "meta.json"):
        src = pdir / name
        if src.is_file():
            shutil.copyfile(src, dest / name)
    an = pdir / "analysis"
    if an.is_dir():
        adest = dest / "analysis"
        adest.mkdir(parents=True, exist_ok=True)
        for src in sorted(an.iterdir()):
            if src.is_file() and src.suffix.lower() in (".json", ".md", ".txt"):
                shutil.copyfile(src, adest / src.name)
    return dest


def _build_brief(store, project_id: str) -> dict:
    try:
        return store.agent_brief(project_id)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}", "project_id": project_id}


def _setup_workspace(store, project_id: str, job_id: str, token: str, base_url: str, cfg: dict) -> tuple[Path, Path]:
    pdir = store.project_dir(project_id)
    workdir = pdir / ".agent_runs" / job_id / "workdir"
    (workdir / ".zcode").mkdir(parents=True, exist_ok=True)
    mcp = {"mcp": {"servers": {"drumscribe": {
        "type": "stdio",
        "command": sys.executable,
        "args": ["-m", "drumscribe.workbench.mcp", "--url", base_url],
        "env": {"DRUMSCRIBE_WORKBENCH_URL": base_url, "DRUMSCRIBE_AGENT_TOKEN": token},
    }}}}
    (workdir / ".zcode" / "config.json").write_text(json.dumps(mcp, ensure_ascii=False, indent=1), encoding="utf-8")
    prompt = _PROMPT_PATH.read_text(encoding="utf-8") if _PROMPT_PATH.is_file() else "You are a transcription review agent."
    brief = _build_brief(store, project_id)
    brief_json = json.dumps(brief, ensure_ascii=False, indent=1)
    # Keep the brief digestible: drop the stage param schemas into a compact line list if huge.
    agents_md = prompt + "\n\n## 项目简报（自动生成）\n\n```json\n" + brief_json[:24000] + "\n```\n"
    (workdir / "AGENTS.md").write_text(agents_md, encoding="utf-8")
    task = (
        f"请对项目 `{project_id}` 执行主动校正任务。\n"
        "先调用 `guide` 和 `get_brief`，再调用 `diagnose` 获取完整诊断，按 AGENTS.md 的流程逐项处理：\n"
        "复核 review 队列、审计 active 已做修改、统一相似小节不一致、处理覆盖诊断里的漏音，并验证后应用改动，"
        "最后 `render` 并调用 `finish_agent_session` 提交结构化报告。\n\n"
        "项目简报：\n```json\n" + brief_json[:24000] + "\n```\n"
    )
    prompt_file = workdir / "prompt.md"
    prompt_file.write_text(task, encoding="utf-8")
    return workdir, prompt_file


def _build_command(cfg: dict, workdir: Path, prompt_file: Path, prompt_text: str, project_id: str) -> list[str] | None:
    cmd = cfg.get("command")
    if not cmd:
        return None
    out = []
    replaced_prompt = False
    for arg in cmd:
        s = str(arg)
        if "{prompt_file}" in s or "{prompt_text}" in s:
            replaced_prompt = True
        s = s.replace("{prompt_file}", str(prompt_file)).replace("{prompt_text}", prompt_text)
        s = s.replace("{cwd}", str(workdir)).replace("{project_id}", project_id)
        out.append(s)
    if not replaced_prompt:
        out.append(str(prompt_file))
    return out


def _log_line(path: Path, latest: Path, line: str) -> None:
    for p in (path, latest):
        try:
            with p.open("a", encoding="utf-8") as f:
                f.write(line.rstrip("\r\n") + "\n")
        except OSError:
            pass


def _agent_snapshot(pdir: Path) -> dict:
    """Cheap snapshot of project artifacts the running agent may be changing."""
    snap = {"revision": 0, "tracks": {}, "decisions": 0, "stages": 0, "stage": None,
            "report": False, "diag": False}
    try:
        d = json.loads((pdir / "edits.json").read_text(encoding="utf-8"))
        snap["revision"] = int(d.get("revision") or 0)
        snap["tracks"] = {str(k): len(v) for k, v in (d.get("notes") or {}).items() if isinstance(v, list)}
    except (OSError, ValueError):
        pass
    try:
        dec = json.loads((pdir / "analysis" / "review_decisions.json").read_text(encoding="utf-8"))
        snap["decisions"] = len(dec) if isinstance(dec, dict) else 0
    except (OSError, ValueError):
        pass
    try:
        runs = json.loads((pdir / "analysis" / "stage_runs.json").read_text(encoding="utf-8"))
        if isinstance(runs, list):
            snap["stages"] = len(runs)
            snap["stage"] = runs[-1] if runs and isinstance(runs[-1], dict) else None
    except (OSError, ValueError):
        pass
    snap["report"] = (pdir / "analysis" / "agent_report.json").is_file()
    snap["diag"] = (pdir / "analysis" / "agent_diagnosis.json").is_file()
    return snap


def run_agent_job(store, job_id: str) -> None:
    """Execute one agent job: backup, build workspace, launch CLI, stream log, finalize job."""
    job = store.jobs.get(job_id)
    if job is None:
        return
    project_id = job["project_id"]
    pdir = store.project_dir(project_id)
    logs_dir = pdir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / f"{job_id}.log"
    latest = pdir / "job.log"
    store.jobs.update(job_id, log_path=f"logs/{job_id}.log")
    cfg = load_agent_config()
    base_url = str(cfg.get("base_url") or "http://127.0.0.1:8768")
    token = str(job.get("token") or "")
    try:
        create_agent_backup(pdir, job_id)
    except OSError:
        pass
    lines: list[str] = []
    lines_lock = threading.Lock()

    def _record(line: str) -> None:
        _log_line(log_path, latest, line)
        with lines_lock:
            lines.append(line)
            if len(lines) > 400:
                del lines[:-400]

    def _tail() -> list[str]:
        with lines_lock:
            return list(lines[-40:])

    workdir, prompt_file = _setup_workspace(store, project_id, job_id, token, base_url, cfg)
    prompt_text = ("请阅读当前工作区的 AGENTS.md 与 prompt.md，并严格按其中的流程与规则，"
                   f"对项目 {project_id} 执行主动校正任务。先调用 guide 和 get_brief。")
    command = _build_command(cfg, workdir, prompt_file, prompt_text, project_id)
    _record(f"[agent] project={project_id} job={job_id} started={time.strftime('%Y-%m-%d %H:%M:%S')}")
    store.jobs.update(job_id, progress=0.05, log_tail=_tail())
    if not command:
        msg = ("未配置 AI 校正 CLI 命令：请在仓库根目录创建 agent.local.json（见 workbench/agent.py 说明）"
               "或设置环境变量 DRUMSCRIBE_AGENT_CMD。")
        _record(f"[agent] {msg}")
        store.jobs.update(job_id, status="failed", finished=time.time(), error=msg[:500], log_tail=_tail())
        return
    _log_line(log_path, latest, "[agent] command: " + " ".join(command))
    env = dict(os.environ)
    for key, val in (cfg.get("env") or {}).items():
        if isinstance(key, str) and isinstance(val, str):
            env[key] = val
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["DRUMSCRIBE_WORKBENCH_URL"] = base_url
    env["DRUMSCRIBE_AGENT_TOKEN"] = token
    popen_kw: dict = {}
    if os.name == "nt":
        popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kw["start_new_session"] = True
    try:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                text=True, encoding="utf-8", errors="replace", bufsize=1,
                                cwd=str(workdir), env=env, **popen_kw)
    except OSError as exc:
        msg = f"无法启动 AI 校正 CLI：{exc}"
        _record(f"[agent] {msg}")
        store.jobs.update(job_id, status="failed", finished=time.time(), error=msg[:500], log_tail=_tail())
        return
    store.jobs.set_proc(job_id, proc)
    timeout = float(cfg.get("timeout_seconds") or 1800)
    timed_out = {"v": False}
    started_at = time.time()
    store.jobs.update(job_id, progress=0.08, log_tail=_tail())

    def _timeout():
        timed_out["v"] = True
        _terminate_process(proc)

    timer = threading.Timer(timeout, _timeout)
    timer.daemon = True
    timer.start()

    stop_monitor = threading.Event()

    def _monitor():
        prev = _agent_snapshot(pdir)
        last_hb = started_at
        while not stop_monitor.wait(MONITOR_INTERVAL):
            now = time.time()
            snap = _agent_snapshot(pdir)
            events = []
            if snap["revision"] > prev["revision"]:
                total = sum(snap["tracks"].values())
                events.append(f"[agent] 已修改音符 revision {snap['revision']} · {total} 音符 / {len(snap['tracks'])} 轨")
            if snap["decisions"] > prev["decisions"]:
                events.append(f"[agent] 复核决定 {snap['decisions']} 条")
            if snap["stages"] > prev["stages"]:
                st = snap["stage"] or {}
                events.append(f"[agent] 阶段重跑 {st.get('stage')} (changed_notes={st.get('changed_notes')})")
            if snap["report"] and not prev["report"]:
                events.append("[agent] 已提交结构化报告")
            if snap["diag"] and not prev["diag"]:
                events.append("[agent] 已生成诊断")
            for ev in events:
                _record(ev)
            elapsed = now - started_at
            if now - last_hb >= HEARTBEAT_SECONDS:
                _record(f"[agent] 运行中 {int(elapsed // 60):02d}:{int(elapsed % 60):02d} · "
                        f"revision {snap['revision']} · 阶段 {snap['stages']} · 复核 {snap['decisions']}")
                last_hb = now
            prog = min(0.9, 0.08 + 0.82 * elapsed / max(60.0, timeout))
            store.jobs.update(job_id, progress=round(prog, 3), log_tail=_tail())
            prev = snap

    monitor = threading.Thread(target=_monitor, name=f"workbench-agent-monitor-{job_id}", daemon=True)
    monitor.start()
    last_save = 0.0
    try:
        assert proc.stdout is not None
        with log_path.open("a", encoding="utf-8") as logf, latest.open("a", encoding="utf-8") as latestf:
            for raw in proc.stdout:
                line = raw.rstrip("\r\n").split("\r")[-1].rstrip()
                if not line or line.startswith("ZCode Built-in "):
                    continue
                for f in (logf, latestf):
                    f.write(line + "\n")
                    f.flush()
                with lines_lock:
                    lines.append(line)
                    if len(lines) > 400:
                        del lines[:-400]
                if time.time() - last_save > 0.8:
                    store.jobs.update(job_id, log_tail=_tail())
                    last_save = time.time()
            code = proc.wait()
        try:
            proc.stdout.close()
        except OSError:
            pass
    except Exception as exc:  # noqa: BLE001
        timer.cancel()
        stop_monitor.set()
        _terminate_process(proc)
        store.jobs.clear_proc(job_id)
        cur = store.jobs.get(job_id)
        if cur is not None and cur.get("status") != "cancelled":
            store.jobs.update(job_id, status="failed", finished=time.time(),
                              error=f"AI 校正任务异常：{type(exc).__name__}: {exc}"[:500], log_tail=_tail())
        return
    finally:
        timer.cancel()
        stop_monitor.set()
        monitor.join(timeout=2.0)
    store.jobs.clear_proc(job_id)
    cur = store.jobs.get(job_id) or {}
    if cur.get("status") == "cancelled":
        return
    if timed_out["v"]:
        msg = f"AI 校正超时（{int(timeout)} 秒）"
        _record(f"[agent] {msg}")
        store.jobs.update(job_id, status="failed", finished=time.time(), error=msg, log_tail=_tail())
        return
    report_path = pdir / "analysis" / "agent_report.json"
    has_report = report_path.is_file()
    if code == 0:
        msg = "AI 校正完成" + ("（已提交报告）" if has_report else "（未提交结构化报告）")
        _record(f"[agent] {msg}")
        store.jobs.update(job_id, status="done", finished=time.time(), progress=1.0, error=None,
                          log_tail=_tail(), has_report=has_report,
                          report_path="analysis/agent_report.json" if has_report else None)
    else:
        with lines_lock:
            snapshot_lines = list(lines)
        err = next((x for x in reversed(snapshot_lines) if "Error" in x or "Traceback" in x), "")
        if not err and snapshot_lines:
            err = snapshot_lines[-1]
        _record(f"[agent] exit {code}: {err}")
        store.jobs.update(job_id, status="failed", finished=time.time(),
                          error=f"AI 校正退出码 {code}: {err}"[:500], log_tail=_tail())
