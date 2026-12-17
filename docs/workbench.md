# drumscribe 工作台（自动扒谱 + DAWproject 播放 + 轨道/音符编辑）

工作台把自动扒谱、DAWproject 播放、轨道/音符编辑和重渲染合并成一个产品：

- `src/drumscribe/project.py` — DAWproject 解析器（`project.xml` / `metadata.xml` / `audio/*` / `plugins/*`），
  统一输出项目模型：`tempo_points`、`time_signatures`、`markers`、`tracks`（audio / notes）、`clips`、`notes`、
  `plugin`、`preview_audio_track` 关联，以及 `total_beats` / `duration_seconds`。`beat_to_seconds` 支持 hold 与
  linear 速度段。
- `src/drumscribe/workbench/store.py` — 项目存储（`projects/<id>/`）、导入/上传、音频解包缓存、波形 peaks、侧车读取、
  复核队列与决定、后台任务队列（`_jobs.json` 持久化、`logs/<job_id>.log` 每个任务单独日志）、编辑叠加层
  `edits.json`、`render_state.json`。
- `src/drumscribe/workbench/edit_ops.py` — 轨道参数/音符 CRUD、复核决定与 `render()`；验证所有输入范围并拒绝未知字段。
- `src/drumscribe/workbench/rebuild.py` — 由编辑后的模型重写 `Song.dawproject`（保留原有音频/插件 ZIP 条目）、
  重新生成 `midi/*.mid` / `*_preview.mid` / `Song_instruments.mid`、`scores/*.musicxml` / `.pdf`（鼓谱除外）、
  `audio/*_preview.wav` 并更新 ZIP 中的预览音频。
- `src/drumscribe/ui/workbench_server.py` — FastAPI 应用：`/api/projects`、`/api/jobs`、`/api/guide`、Pydantic
  请求模型（驱动 `/openapi.json`）与只读保护。
- `src/drumscribe/ui/static/workbench/` — 工作台前端（无构建步骤的 ES module）：项目列表、DAW 时间轴、
  Web Audio 播放器、轨道编辑、文件产物、分析 JSON、复核队列、新建扒谱与导入。
- `src/drumscribe/workbench/client.py` + `__main__.py` — Python 客户端与 CLI；`/api/guide` 给出机器可读能力清单。
- `src/drumscribe/transcribe/` — 自动扒谱管线；输出直接写入 `projects/<id>/`。

## 启动

```bash
python -m drumscribe.ui [--host 127.0.0.1] [--port 8768] [--projects FOLDER] [--read-only]
```

`--projects` 默认为 `$DRUMSCRIBE_PROJECTS` 或仓库下 `projects/`；默认端口 **8768**，与 `WorkbenchClient()` /
`python -m drumscribe.workbench` 默认地址一致。Windows 的 `start-drumscribe-server.cmd` 使用
`--host 127.0.0.1 --port 8768 --projects <仓库>/projects` 并打开浏览器。`--read-only` 设置
`DRUMSCRIBE_READ_ONLY=1`，所有 POST/PUT/PATCH/DELETE 接口返回 403。

安全边界：默认只监听本机；上传音频上限 512 MB，导入 DAWproject 上限 2 GB（并限制解压后总大小与单文件大小，拒绝空轨道/
无法解析的 XML）；`/file/{rel}` 仅允许分析、MIDI、乐谱、Serum、音频、分轨、日志、报告等产物，不暴露 `meta.json`、
`edits.json`、原始上传文件或 `.dawproject`（工程文件走 `/dawproject`）；`/audio/{path}` 只提供 ZIP 内 `audio/`
下音频扩展名的条目。

## 项目模型

`GET /api/projects/{id}` 返回解析后的模型，应用 `edits.json` 叠加层后的效果：

```json
{
  "id": "song-id", "title": "Song", "artist": "",
  "revision": 0, "edited": false, "needs_render": false, "stale": [],
  "tempo_points": [{"beat": 0, "bpm": 186.0, "interpolation": "hold"}],
  "time_signatures": [{"beat": 0, "numerator": 4, "denominator": 4}],
  "markers": [{"beat": 16, "name": "A"}],
  "tracks": [
    {"id": "idTrack6", "name": "Mix (reference)", "kind": "audio", "volume": 1.0, "pan": 0.5,
     "mute": false, "is_preview": false, "preview_for": null, "preview_audio_track": null, "plugin": null,
     "clips": [{"start_beat": 16.006902, "duration_beats": 108.5, "audio": "audio/mix.wav",
                "duration_seconds": 35.0, "sample_rate": 44100, "channels": 2, "warps": [[0, 0], [108.5, 35]]}]},
    {"id": "idTrack72", "name": "Bass", "kind": "notes", "preview_audio_track": "idTrack51",
     "plugin": {"name": "Serum 2", "id": "...", "state": "plugins/serum_bass.vstpreset"},
     "notes": [{"id": "idTrack72:0", "time": 16.0, "duration": 1.04, "pitch": 34, "velocity": 95, "channel": 0}]},
    {"id": "idTrack51", "name": "Bass (preview)", "kind": "audio", "is_preview": true, "preview_for": "idTrack72"}
  ],
  "total_beats": 126.0, "duration_seconds": 40.645,
  "audio_files": ["audio/bass_preview.wav", "audio/mix.wav", "..."],
  "has_sidecars": true, "analysis_files": [{"name": "audit.json", "size": 1234}],
  "artifacts": [{"kind": "midi", "name": "bass.mid", "path": "midi/bass.mid", "size": 1093, "url": "..."}]
}
```

生成工程里名为 `<NoteTrack> (preview)` 的音频轨会自动标记为 `is_preview` 并挂到对应 MIDI 轨的
`preview_audio_track`：工作台只显示一个可播放的乐器通道，音频来源用预览文件，避免与预览轨重复发声。没有
预览音频的音符轨（包括鼓轨）使用浏览器内置 Web Audio 合成器（鼓轨按鼓音色触发，不依赖 `channel=9`）。

## 播放引擎

- `GET /api/projects/{id}/audio/{audio_path}` 按需从 `.dawproject` ZIP 解出音频到 `.cache/audio/` 并返回（支持
  HEAD/Range、正确 MIME 类型）；`/peaks/{audio_path}?columns=N` 计算 min/max 波形 peaks 并缓存（sndfile 失败的
  格式回退 librosa）。
- 前端用 Web Audio：每个可听通道一个 `GainNode -> StereoPanner -> master`；播放从当前位置给每个 clip
  调度 `AudioBufferSource`，使用 tempo 积分（hold 与 linear 均正确）和 clip 的 `Warps` 计算开始时间与音频偏移；
  单个音频文件加载失败只跳过该 clip 并提示，不会中断整曲播放；支持 mute、solo、音量、监听分组（参考 Mix / 分轨 /
  扒谱 MIDI / 全部）、定位、整曲循环。
- 限制：浏览器把音频完整解码进内存（默认只加载「参考 Mix」1 条；切到分轨/MIDI 才会继续加载对应文件）；clip 的
  非均匀 `Warps` 变速暂不通过 playbackRate 还原。

## 轨道 / MIDI 编辑与重渲染

编辑以项目为单位保存在 `projects/<id>/edits.json`（单调递增 `revision`），字节级原始 `.dawproject` 作为基线；
任何修改后 `needs_render=true`，调用 `POST /api/projects/{id}/render` 将编辑写入派生文件并记录
`render_state.json`。

| 接口 | 请求体 | 说明 |
|---|---|---|
| `PATCH /api/projects/{id}/tracks/{track_id}` | `{name?, volume?, pan?, mute?, color?}` | 音量 0..2、声像 0..1；未知字段拒绝 |
| `PUT /api/projects/{id}/tracks/{track_id}/notes` | `{notes:[{time,duration,pitch,velocity?,channel?}]}` | 替换整条 MIDI 轨音符 |
| `POST /api/projects/{id}/tracks/{track_id}/notes` | `{time,duration,pitch,velocity?,channel?}` | 添加一个音符（返回新 index） |
| `PATCH /api/projects/{id}/tracks/{track_id}/notes/{index}` | 任意子集 `{time?,duration?,pitch?,velocity?,channel?}` | 修改排序后 index 对应的音符 |
| `DELETE /api/projects/{id}/tracks/{track_id}/notes/{index}` | — | 删除音符 |
| `POST /api/projects/{id}/render` | `{targets?: [...], track_ids?: [...]}`（可空） | 目标：`dawproject, preview, midi, musicxml, pdf`（也接受 `serum, audit, report` 并返回未重建提示） |
| `POST /api/projects/{id}/review/decisions` | `{decisions:[{id:"r0", decision:"accepted"|"rejected"|"open"}]}` | 持久化复核决定到 `analysis/review_decisions.json` |

校验：`time >= 0` 有限数、`0 < duration <= 4096`、`pitch` 为 0..127 整数、`velocity` 0..127、`channel` 0..15；
批量上限 5000 音符；非 MIDI 轨不能写音符；修改/渲染在项目有排队/运行中的扒谱任务时返回 409。编辑和渲染原子写入
临时文件后替换；渲染失败时保留旧产物并返回错误。

`render` 重建内容：
- `dawproject`：修补 `project.xml` 的轨道名称/音量/声像/静音、音符（含 `<Notes>` 的 time/duration/key/vel/channel）
  与预览音频的 duration/channels/sampleRate/warps，流式复制其余 ZIP 条目（保留音频与插件 State），校验后
  `os.replace`。
- `preview`：用 FluidSynth 按预览 clip 的本地拍点重新渲染 `audio/<role>_preview.wav`（或对应外部预览 clip 文件名），
  同步写入 ZIP 和项目目录 sidecar；FluidSynth 不可用时给出 warning 并标记 stale。
- `midi`：重建每个角色 `midi/{drums,bass,vocal,chords}.mid`、对应的 `*_preview.mid` 以及 `Song_instruments.mid`。
- `musicxml` / `pdf`：重建贝斯（TAB）、人声、和弦 MusicXML 并尝试 MuseScore 渲染 PDF；鼓谱重建需要鼓量化器
  bars，当前跳过并标记 `scores/drums.musicxml` 为 stale（warning 明确提示）。
- `serum` / `audit` / `report`：当前 render 不重建，返回 warnings 并标记 stale；Serum 音色在轨道编辑后可继续使用
  原 patch。

任务队列把每次 `drumscribe.transcribe` 运行写入 `_staging/<job_id>/`，成功后才清空旧输出并合并到项目目录；失败/
取消不会留下半成品或污染已有工程。取消任务会终止整个子进程树（Windows `taskkill /T /F`；POSIX 进程组 SIGTERM）。

## API 一览

| 接口 | 说明 |
|---|---|
| `GET /api/health`、`/api/guide`、`/openapi.json`、`/docs` | 健康检查（含 `projects_root`/`read_only`）、机器可读指南、OpenAPI |
| `GET /api/projects` / `POST /api/projects` / `/upload` / `/import` | 项目列表 / 本地路径扒谱 / 原始音频上传 / DAWproject 导入 |
| `GET /api/projects/{id}`、`/tracks`、`/dawproject`、`/audio/{path}`、`/peaks/{path}` | 模型、轨道、工程下载、音频与波形 |
| `GET /api/projects/{id}/analysis[/name]`、`/artifacts`、`/file/{rel}` | 分析 JSON/Markdown（Markdown 以 `text/markdown` 返回）、递归文件产物、文件下载 |
| `GET /api/projects/{id}/review`、`POST .../review/decisions` | 复核队列（带 id/decision/project_time_s）与决定保存 |
| `PATCH .../tracks/{tid}`、`PUT/POST/PATCH/DELETE .../tracks/{tid}/notes...`、`POST .../render` | 编辑与重渲染 |
| `POST /api/projects/{id}/retranscribe` | 重新运行完整扒谱（支持与创建相同的 `options`） |
| `GET /api/jobs`、`/api/jobs/{id}`、`/api/jobs/{id}/log`、`POST /api/jobs/{id}/cancel` | 任务列表/状态/完整日志/取消 |

扒谱参数（`POST /api/projects` 的 `options`、上传 query 的 `options` JSON、`retranscribe` 的 `options`）——统一校验，
未知键或错误类型返回 400：

- 布尔：`drums, bass, vocals, chords, serum, active, pdf, sections, game, mvsep_drumsep, reuse_game, btc`
  （`no_btc` 作为 `btc:false` 的别名兼容）
- 数值/字符串：`start_bar` 1..64（默认 5）、`audio_shift_ms` ±5000、`sample_rate` 0 或 8000..192000、`artist` ≤200 字符、
  `reference_source` 为存在的路径。

## 测试

- `tests/test_workbench.py`：解析器（轨道/片段/音符/预览映射/hold+linear tempo 积分）、存储（导入、音频解包、
  peaks、递归 artifacts、review 时间换算、路径安全、文件白名单）、编辑（track/note CRUD、校验、持久化、
  edit→render 回读 DAWproject/MIDI/preview）、复核决定、选项校验与 CLI 参数映射、任务队列（成功/失败/日志/持久化、
  取消杀子进程树、staging 原子提交）、REST API（guide/import/analysis/artifacts/review/编辑/render/上传校验/
  malformed XML 400/只读 403）。
- `tests/frontend/workbench.test.cjs`：hold/linear tempo 积分与反算、拍号/小节、复核过滤、音频扩展名等纯函数。
- 浏览器端到端（无头 Edge CDP）：打开项目、时间轴/采样/播放 Mix 与 MIDI 预览、滚动层级与 marker/小节号
  不重叠、分析 Markdown 与文件产物标签页、复核中文本地化/接受决定/点击行列定位播放、编辑标签页改音量+改音符+加音符+
  点击「重新渲染」完成并清除 `needs_render`、1024px 分析双栏可见、0 JS 错误。
