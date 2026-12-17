# drumscribe 工作台（自动扒谱 + DAWproject 播放）

工作台把自动扒谱和 DAWproject 播放合并成一个产品：

- `src/drumscribe/project.py` — DAWproject 解析器（`project.xml` / `metadata.xml` / `audio/*` / `plugins/*`），
  统一输出项目模型：`tempo_points`、`time_signatures`、`markers`、`tracks`（audio / notes）、`clips`、`notes`、
  `plugin`、`preview_audio_track` 关联，以及 `total_beats` / `duration_seconds`。
- `src/drumscribe/workbench/store.py` — 项目存储（`projects/<id>/`）、导入/上传、音频解包缓存、波形 peaks、
  侧车读取、复核队列转换、后台 `transcription` 任务队列（`_jobs.json` 持久化）。
- `src/drumscribe/ui/workbench_server.py` — FastAPI 应用：`/api/projects`、`/api/jobs`、`/api/guide` 与静态前端。
- `src/drumscribe/ui/static/workbench/` — 工作台前端（无构建步骤的 ES module）：项目列表、DAW 时间轴、
  Web Audio 播放器、分析 JSON、复核队列、新建扒谱与导入。
- `src/drumscribe/workbench/client.py` + `__main__.py` — Python 客户端与 CLI；`/api/guide` 给出机器可读能力清单。
- `src/drumscribe/transcribe/` — 自动扒谱管线（原 `stage1` 包已更名）；输出直接写入 `projects/<id>/`。

## 启动

```bash
python -m drumscribe.ui [--host 127.0.0.1] [--port 8765] [--projects FOLDER] [--read-only]
```

`--projects` 默认为 `$DRUMSCRIBE_PROJECTS` 或仓库下 `projects/`。Windows 的 `start-drumscribe-server.cmd`
使用 `--host 0.0.0.0 --port 8768 --projects <仓库>/projects` 并打开浏览器。`--read-only` 设置
`DRUMSCRIBE_READ_ONLY=1`（前端任务/写操作按需可扩展检查）。

## 项目模型

`GET /api/projects/{id}` 返回：

```json
{
  "id": "song-id",
  "title": "Song",
  "artist": "",
  "tempo_points": [{"beat": 0, "bpm": 186.0, "interpolation": "hold"}],
  "time_signatures": [{"beat": 0, "numerator": 4, "denominator": 4}],
  "markers": [{"beat": 16, "name": "A"}],
  "tracks": [
    {"id": "idTrack6", "name": "Mix (reference)", "kind": "audio",
     "volume": 1.0, "pan": 0.5, "mute": false, "color": "", "is_preview": false,
     "preview_for": null, "preview_audio_track": null, "plugin": null,
     "clips": [{"start_beat": 16.006902, "duration_beats": 108.5, "audio": "audio/mix.wav",
                "duration_seconds": 35.0, "sample_rate": 44100, "channels": 2, "warps": [[0, 0], [108.5, 35]]}]},
    {"id": "idTrack72", "name": "Bass", "kind": "notes", "preview_audio_track": "idTrack51",
     "plugin": {"name": "Serum 2", "id": "...", "state": "plugins/serum_bass.vstpreset"},
     "notes": [{"time": 16.0, "duration": 1.04, "pitch": 34, "velocity": 95, "channel": 0}], "clips": []},
    {"id": "idTrack51", "name": "Bass (preview)", "kind": "audio", "is_preview": true, "preview_for": "idTrack72"}
  ],
  "total_beats": 126.0,
  "duration_seconds": 40.645,
  "audio_files": ["audio/bass_preview.wav", "audio/mix.wav", "..."],
  "has_sidecars": true,
  "analysis_files": [{"name": "audit.json", "size": 1234}],
  "artifacts": [{"kind": "midi", "name": "bass.mid", "path": "midi/bass.mid", "size": 1093}]
}
```

生成工程里名为 `<NoteTrack> (preview)` 的音频轨会自动标记为 `is_preview` 并挂到对应 MIDI 轨的
`preview_audio_track`：工作台只显示一个可播放的乐器通道，音频来源用预览文件，避免与预览轨重复发声。没有
预览音频的音符轨会使用浏览器内置 Web Audio 合成器（按时间轴调度音符）。

## 播放引擎

- 服务端 `GET /api/projects/{id}/audio/{audio_path}` 按需从 `.dawproject` ZIP 解出音频到
  `projects/<id>/.cache/audio/` 并返回（带媒体类型），`/peaks/...` 计算 min/max 波形 peaks 并缓存。
- 前端用 Web Audio：每个可听通道一个 `GainNode -> StereoPanner -> master`；播放从当前位置给每个 clip
  调度 `AudioBufferSource`，使用 tempo 积分（`beatToSeconds` / `secondsToBeat`）和 clip 的 `Warps` 计算开始时间与
  音频偏移；支持 mute、solo、音量、监听分组（参考 Mix / 分轨 / 扒谱 MIDI / 全部）、定位、整曲循环。
- tempo 积分对 `hold` 速度点逐段积分；`linear` 速度段在工作台前端/后端均做近似处理（当前生成工程全部为 hold）。

## 任务与 API

- `POST /api/projects`：JSON `{audio_path, title?, options?}`；`options` 可含 `drums/bass/vocals/chords/
  serum/active/pdf/sections/game` 布尔值和 `reuse_game/no_btc`；启动 `python -m drumscribe.transcribe`。
- `POST /api/projects/upload?filename=...&title=...&options=<url-encoded JSON>`：原始音频字节。
- `POST /api/projects/import?filename=...&title=...`：原始 `.dawproject` ZIP 字节；写入
  `projects/<id>/<filename>` 和 `meta.json`。
- 任务在单工作线程队列中按提交顺序运行，`jobs/<id>/log` 写入项目目录 `job.log`，`_jobs.json` 持久化状态/日志尾部；
  服务重启时运行中的任务标记失败并给出提示。
- 侧车安全：`analysis/{name}` 只允许分析目录内的 `.json/.md/.txt` 单层文件名；`file/{rel}` 禁止 `..`、`.cache`、
  下划线目录；`audio/{path}` 必须存在于 DAWproject ZIP 内。

## Agent 工作流

```python
from drumscribe.workbench import WorkbenchClient

wb = WorkbenchClient()                           # 默认 http://127.0.0.1:8768 或 DRUMSCRIBE_WORKBENCH_URL
print(wb.guide())
job = wb.upload("song.flac", title="Song")["job"]
done = wb.wait_job(job["id"], timeout=3600)
project = wb.project("Song")
for item in wb.review("Song", part="bass", severity="high")["items"]:
    print(item["bar"], item["beat_in_bar"], item["kind"], item["candidates"])
wb.download_dawproject("Song", "out/Song.dawproject")
```

CLI：`python -m drumscribe.workbench --url http://127.0.0.1:8768 <command>`（`guide/list/show/transcribe/upload/
import-dawproject/review/analysis/artifacts/download/retranscribe/jobs/job/wait/cancel`），输出 JSON，适合脚本或
其他 Agent 调用。

## 测试

- `tests/test_workbench.py`：解析器（轨道/片段/音符/预览映射/tempo 积分）、项目存储（导入、音频解包、peaks、
  review 过滤与时间换算、路径安全）、任务队列（成功/失败/日志/持久化）、REST API（guide/导入/分析/复核/音频/
  peaks/上传校验/任务生命周期/retranscribe）。
- `tests/frontend/workbench.test.cjs`：tempo 积分与复核过滤纯函数测试。
- 浏览器端到端：`work/experiments/cdp_workbench_test.mjs` / `cdp_workbench_full.mjs` / `cdp_workbench_actions.mjs`
  用无头 Edge CDP 验证首页、打开项目、时间轴渲染、Mix/MIDI 播放（AudioContext running、真实峰值、时间推进）、
  mute/solo、scrub、review 点击定位播放、分析 JSON、UI 导入 DAWproject、UI 新建扒谱任务全流程，0 JS 错误。
