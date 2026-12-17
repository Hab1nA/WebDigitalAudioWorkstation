# drumscribe 工作台（自动扒谱 + DAWproject 播放 + 轨道/音符编辑）

工作台把自动扒谱、DAWproject 播放、轨道/音符编辑和重渲染合并成一个产品：

- `src/drumscribe/project.py` — DAWproject 解析器（`project.xml` / `metadata.xml` / `audio/*` / `plugins/*`），
  统一输出项目模型：`tempo_points`、`time_signatures`、`markers`、`tracks`（audio / notes）、`clips`、`notes`、
  `plugin`、`preview_audio_track` 关联，以及 `total_beats` / `duration_seconds`。`beat_to_seconds` 支持 hold 与
  linear 速度段。
- `src/drumscribe/workbench/store.py` — 项目存储（`projects/<id>/`）、导入/上传、项目标题/艺人更新（同步
  `meta.json` 与工程内 `metadata.xml`）、项目永久删除（任务运行中返回 409，删除目录/暂存/终态任务记录）、音频解包缓存、
  波形 peaks、侧车读取、复核队列与决定、后台任务队列（`_jobs.json` 持久化、`logs/<job_id>.log` 每个任务单独日志）、
  编辑叠加层 `edits.json`、`render_state.json`。
- `src/drumscribe/workbench/edit_ops.py` — 轨道参数/音符 CRUD、复核决定与 `render()`；验证所有输入范围并拒绝未知字段。
- `src/drumscribe/workbench/rebuild.py` — 由编辑后的模型重写 `Song.dawproject`（保留原有音频/插件 ZIP 条目）、
  重新生成 `midi/*.mid` / `*_preview.mid` / `Song_instruments.mid`、`scores/*.musicxml` / `.pdf`（鼓谱除外）、
  `audio/*_preview.wav` 并更新 ZIP 中的预览音频。
- `src/drumscribe/ui/workbench_server.py` — FastAPI 应用：`/api/projects`、`/api/jobs`、`/api/guide`、Pydantic
  请求模型（驱动 `/openapi.json`）与只读保护。
- `src/drumscribe/ui/static/workbench/` — 工作台前端（无构建步骤的 ES module）：项目浏览器、常驻走带条、
  编排时间轴、钢琴卷帘与力度轨、检查器、复核、分类交付、分析文档视图、任务抽屉、新建扒谱与 API 对话框。
  视觉方向为现代平板工作站：哑光石墨表面、1px 细线分区、单一铜色信号强调、暖白播放头、等宽数字读数；
  交互与结构约定参考了 `ouestlabs/audio-ui`（MIT）的公开设计规则，但无第三方前端依赖。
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
`edits.json` 或 `.dawproject`（工程文件走 `/dawproject`）；`/audio/{path}` 只提供 ZIP 内 `audio/`
下音频扩展名的条目。`/file/{rel}?inline=1` 以 `inline` 方式返回 PDF/Markdown/JSON 供「打开」预览，默认仍为附件下载。
`--read-only` 下任务队列不写 `_jobs.json`、不启动 worker，音频/波形缓存写入系统临时目录而非项目目录。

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
- 前端用 Web Audio：每个可听通道一个 `GainNode -> StereoPanner -> master`，master 经 `AnalyserNode` 驱动主电平表；
  播放从当前位置给每个 clip 调度 `AudioBufferSource`，使用 tempo 积分（hold 与 linear 均正确）和 clip 的 `Warps`
  计算开始时间、音频偏移与播放长度；单个音频文件加载失败只跳过该 clip 并提示，不会中断整曲播放。
- 监听来源为三选一：`原曲`（参考 Mix）、`分轨`（其余音频轨）、`MIDI`（扒谱 MIDI 轨，使用预览音频或内置合成器），
  避免分轨与预览叠播；轨道 `M` 直接写入工程静音状态（单一真源），`S` 为会话独奏。主音量滑杆控制 master。
- 编排默认按 MIDI 轨在前、音频轨在后排列，同名声部共用颜色；打开项目时按窗口宽度自动适应全曲（手动缩放后不再自动
  改变，可点「适应窗口」重置）。播放头定位读取 CSS 变量 `--head-w`，即使时间轴在隐藏视图期间重渲染也保持对齐。
- 限制：浏览器把音频完整解码进内存（监听切换时只加载当前可听轨道的文件）；clip 的非均匀 `Warps` 变速暂不通过
  playbackRate 还原。

## 轨道 / MIDI 编辑与重渲染

编辑以项目为单位保存在 `projects/<id>/edits.json`（单调递增 `revision`），字节级原始 `.dawproject` 作为基线；
任何修改后 `needs_render=true`，调用 `POST /api/projects/{id}/render` 将编辑写入派生文件并记录
`render_state.json`。默认 `targets` 为空时重建全部默认目标（`dawproject, preview, midi, musicxml, pdf`）；
显式只传部分 `targets`（或空列表）时仅重建所选目标，未请求的默认目标列入 `stale`，`render_state.partial=true`
且保持之前的完整渲染修订号，因此 `needs_render` 仍为 true，直到一次覆盖全部默认目标的渲染完成。
界面中：点击轨道头选中轨道，在右侧检查器修改名称/颜色/音量（dB）/声像（L/C/R），
`M` 写入工程静音；选中 MIDI 轨后在底部钢琴卷帘中点击选音符、双击空白添加、拖动移动（吸附网格）、拖动右缘改时值、
拖动底部力度条改力度、方向键微调、Delete 删除；所选音符也可在检查器精确修改起始/时值/音高/力度。
MIDI 轨改名时 `render` 会同步重命名对应的 `<Track> (preview)` 轨并在编辑叠加层保留 `role`，重新加载后预览关联与
声部角色不丢失。顶部撤销/重做按钮与 `Ctrl+Z` / `Ctrl+Shift+Z`（或 `Ctrl+Y`）基于编辑历史栈恢复修改前的轨道属性或
整轨音符（最多 60 步，切换项目时清空）；撤销/重做通过同一 REST 编辑接口写入并递增修订号。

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
- 安全边界：预览音频只允许写回项目内 `audio/` 相对路径；导入工程中带 `..`、绝对路径或非音频扩展名的 clip 路径在
  render 时被忽略并标记 stale（`warnings` 提示），不会写出项目目录。外部导入的 `metadata.xml` 超过 1 MiB 会被忽略。
  并发编辑（追加/修改/删除音符、复核标记）在存储锁内完成读改写，不会丢失更新。

任务队列把每次 `drumscribe.transcribe` 运行写入 `_staging/<job_id>/`，成功后才清空旧输出并合并到项目目录；失败/
取消不会留下半成品或污染已有工程。取消任务会终止整个子进程树（Windows `taskkill /T /F`；POSIX 进程组 SIGTERM）。

## API 一览

| 接口 | 说明 |
|---|---|
| `GET /api/health`、`/api/guide`、`/openapi.json`、`/docs` | 健康检查（含 `projects_root`/`read_only`）、机器可读指南、OpenAPI |
| `GET /api/projects` / `POST /api/projects` / `/upload` / `/import` | 项目列表 / 本地路径扒谱 / 原始音频上传 / DAWproject 导入 |
| `GET /api/projects/{id}`、`PATCH /api/projects/{id}`、`DELETE /api/projects/{id}` | 模型；更新标题/艺人；永久删除项目（活动任务 409） |
| `GET /api/projects/{id}/tracks`、`/dawproject`、`/audio/{path}`、`/peaks/{path}` | 轨道、工程下载、音频与波形 |
| `GET /api/projects/{id}/analysis[/name]`、`/artifacts`、`/file/{rel}` | 分析 JSON/Markdown（Markdown 以 `text/markdown` 返回）、递归文件产物（`.dawproject` 产物的 `url` 指向 `/dawproject`，原始音频 `original.*` 可经 `/file` 下载）、文件下载 |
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
- `tests/frontend/workbench.test.cjs`：hold/linear tempo 积分与反算、多拍号变化下的小节/拍计算、复核过滤、
  `snapBeat`、`midiNoteName`、`pianoRollRange`。
- 浏览器端到端（无头 Edge CDP + 临时项目副本）：项目浏览器（含重命名/删除项目）、模态/API/任务抽屉、1440px 编排适配与播放头对齐、
  原曲与 MIDI 监听播放、空格/L 快捷键、钢琴卷帘点击选中/检查器改音高/双击添加/Delete 删除/拖拽移动、
  检查器音量 dB/声像/改名保留鼓组角色/颜色/静音、音频轨片段面板、复核中文本地化/核对标记落盘/候选位置对齐/行点击跳转播放、
  并发追加音符与复核标记不丢失、预览路径穿越被拒绝、角色别名改名保留、部分渲染保持待渲染状态、
  项目标题/艺人更新（含归档 metadata.xml）、项目删除与活动任务 409、
  交付分类与共享试听器/产物 URL 200、分析摘要与 Markdown/JSON 渲染、在非编排视图渲染后返回播放头仍可见且对齐、
  1024px 编排与分析双栏、390px 无页面横向溢出、0 JS 错误。
