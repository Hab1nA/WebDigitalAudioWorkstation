# drumscribe 工作台参考

drumscribe 把自动扒谱、DAWproject 播放、轨道/音符编辑、复核、交付和重新导出合并成一个本地网页产品。
本文档说明当前实现的结构、界面行为、数据模型、API 与测试；自动扒谱算法和实验记录见
[audio-to-daw-project.md](audio-to-daw-project.md)。

## 模块一览

| 路径 | 职责 |
|---|---|
| `src/drumscribe/project.py` | DAWproject 解析：`project.xml` / `metadata.xml` / `audio/*` / `plugins/*` → 项目模型；hold/linear 速度积分；`metadata.xml` 读取上限 1 MiB。 |
| `src/drumscribe/core/audio_metrics.py` | 文件级音频体检（peak/RMS/crest dBFS、削波、有声区间、立体声相关/宽度/平衡、6 频段频谱、分段响度）与 16-bit WAV 切片导出。 |
| `src/drumscribe/workbench/store.py` | `ProjectStore` 与 `JobManager`：项目列表/导入/上传/标题艺人更新/永久删除、job 队列、staging 原子提交、日志、取消、音频解包与 peaks 缓存、侧车/产物白名单、`edits.json` / `render_state.json`。 |
| `src/drumscribe/workbench/audio.py` | `AudioMixin`：工作台音频 inspect / audition 切片（复用 `audio_entry`；只读模式缓存进系统临时目录）。 |
| `src/drumscribe/workbench/edit_ops.py` | `EditMixin`：轨道参数、音符 CRUD、区间批量音符变换、复核决定、`render()`；输入校验、并发锁、局部渲染状态。 |
| `src/drumscribe/workbench/rebuild.py` | 从编辑后模型重建 `Song.dawproject`、MIDI、MusicXML/PDF、预览 WAV；从 `analysis/bass.json` 回挂贝斯滑音；ZIP 保留原条目；安全路径校验。 |
| `src/drumscribe/workbench/mcp.py` | 纯标准库 stdio MCP 适配层：把工作台 REST/`WorkbenchClient` 能力暴露为工具（不含危险删除；含 AI 校正所需的诊断/评分/阶段重跑/批量音符工具）。 |
| `src/drumscribe/workbench/agent.py` | AI 校正运行器：隔离工作区 + `.zcode/config.json`（只挂 stdio MCP）、提示词/简报、启动 CLI、日志/超时/预算、备份与报告。 |
| `src/drumscribe/workbench/agent_tools.py` | `AgentToolsMixin`：批量音符 ops、`diagnose`、`score_edit`、`rerun_stage`、`agent_brief`、`finish_agent_session`。 |
| `src/drumscribe/workbench/restage.py` | 选择性阶段重跑（`drums_fine/drums/bass/vocals/chords/active/sections/key`），参数校验、dry-run 与 sidecar 输出。 |
| `src/drumscribe/workbench/prompts/agent_review.md` | AI 校正 Agent 的定制提示词（工作流、证据原则、预算与报告格式）。 |
| `src/drumscribe/transcribe/{coords,evidence,diagnose}.py` | 项目拍 ↔ 歌曲拍/秒换算、公开反事实评分 API 与特征缓存、全曲诊断（active 审计/模式组/覆盖漏音）。鼓评分在有 `drumsep/` 子分轨时优先使用 `ModelDrumEvidence`（新多标签起音模型的类概率 + 同款起音门控），模型缺失时回退 `SubstemDrumEvidence`（kick/snare/toms/hh/ride/crash 独立证据与 hi-hat 开闭衰减），给出缺失起音候选鼓件/GM 音高排序与模式组 hybrid 推荐。 |
| `src/drumscribe/transcribe/{drum_features,drum_models,drums_fine}.py` | 鼓轨多标签起音模型（v6）：563 维音频特征（DrumSep 子轨公共尺度校准、族内/全声部占比、存在性门控、逐子轨/全鼓轨谱形状与音色（起音/主体/尾部）、全鼓轨频带、衰减/高频）+ 5 维 ADTOF 激活；ExtraTrees 12 类分类（700 棵/`max_features=0.7`/`log_loss`）、可演奏约束、空组起音门控（推理候选 gate 0.20；训练/reference 候选 scale 0.30）、crash/hh_open 强起音补偿、概率上下文消歧（crash→ride、tom_mid→tom_low、snare→snare_ghost）、同类 40 ms NMS 去重、kick/snare 无同名子轨特征掩码；`label_fine` 优先新模型并回退旧细分路径。训练脚本 `scripts/train_drum_onset_model.py` 支持 `--criterion/--trees/--max-features/--threshold-domain` 及可选增强/全混音缓存行实验（v6 最终模型为 raw-only 训练 + combined 阈值校准；2026-12-20 起仅 `ride` 类替换为 MDB raw + 16 首 Enchor fan chart 行增广的适配器，其余类/阈值不变，见 `docs/drum-transcription.md` §4.10），评测与边界见 `docs/drum-transcription.md`。 |
| `src/drumscribe/ui/workbench_server.py` | FastAPI 应用：REST 接口、Pydantic 模型/OpenAPI、只读中间件、上传/导入限额、静态工作台托管。 |
| `src/drumscribe/ui/desktop.py` | 桌面壳（pywebview / WebView2）：后台线程启动同一 FastAPI 服务并打开原生窗口；已运行服务时附着连接；关闭时确认运行中任务并停服；`--debug` 打开 DevTools。 |
| `src/drumscribe/ui/static/workbench/{index.html,workbench.css,workbench.js}` | 无构建步骤的原生 ES module 前端：项目浏览器、走带条、编排时间轴、钢琴卷帘/力度轨、检查器、复核、交付、分析、任务抽屉、新建扒谱/重命名/API 对话框。 |
| `src/drumscribe/workbench/client.py` + `__main__.py` | 纯标准库 `WorkbenchClient` 与 CLI；入口脚本 `drumscribe` / `drumscribe-workbench`。 |
| `src/drumscribe/transcribe/` | 自动扒谱管线（分轨 → 节拍 → 各声部 → 主动评估 → 预览/乐谱/Serum → DAWproject），产物写入 `projects/<id>/`。 |

## 启动与配置

```bash
python -m drumscribe.ui [--host 127.0.0.1] [--port 8768] [--projects FOLDER] [--read-only]
```

- `--projects` 默认为 `$DRUMSCRIBE_PROJECTS` 或仓库下 `projects/`。
- 默认端口 **8768**，与 `WorkbenchClient()` / `python -m drumscribe.workbench` 默认地址一致。
- 桌面窗口模式：`python -m drumscribe.ui.desktop [--host] [--port] [--projects] [--read-only] [--debug]`
  （入口脚本 `drumscribe-desktop`；Windows 双击 `start-drumscribe-app.cmd`）。参数与浏览器模式相同，额外支持：
  - 在同一进程内后台线程启动本地 HTTP 服务并打开 WebView2 原生窗口；下载走系统「另存为」对话框，
    `target=_blank` 的文档/日志链接交给系统默认浏览器打开；`--debug` 启用 WebView2 DevTools 与右键菜单。
  - 若目标端口已有工作台服务（`/api/health` 返回 ok），窗口直接附着，关闭窗口不会停止该服务；
    若端口被其他程序占用则报错退出。
  - 否则窗口拥有该本地服务，关闭窗口时停止它；若仍有 queued/running 任务，会先弹出确认框。
- Windows：`start-drumscribe-server.cmd` 使用 `--host 127.0.0.1 --port 8768 --projects <仓库>/projects` 并自动打开浏览器；
  `stop-drumscribe-server.cmd` 停止占用 8768 端口的进程。
- `--read-only` 设置 `DRUMSCRIBE_READ_ONLY=1`：所有 `POST/PUT/PATCH/DELETE` 返回 403；前端禁用写操作；
  任务队列不启动 worker、不写 `_jobs.json`；音频/peaks 缓存写入系统临时目录而不是项目目录。
- 其他环境变量：`DRUMSCRIBE_WORKBENCH_URL`（客户端/CLI 目标）、`DRUMSCRIBE_DEVICE`（模型设备）、
  `DRUMSCRIBE_MSCORE`（MuseScore CLI）、`UV_OFFLINE=1`。

## 界面与交互

视觉方向：现代平板仪器工作站——哑光石墨表面、1px 细线分区、单一铜色信号强调、暖白播放头、等宽/表格式数字读数。
无第三方前端依赖；结构/状态约定参考了 `ouestlabs/audio-ui`（MIT）的公开设计规则，未复制其组件。

### 首页 / 项目浏览器

- 表格列出 `projects/<id>/` 项目：名称/艺人/id、时长、速度、轨道数、音符数、状态；支持键盘 `Enter/Space` 打开。
- 每行提供铅笔「编辑项目信息」与垃圾桶「删除项目」按钮；活动任务期间删除按钮禁用（后端返回 409）；
  尚未生成 `.dawproject` 的项目禁用重命名。
- `新建扒谱` 打开模态框：上传音频或本机路径、标题/艺人、四个声部开关、三个生成项；`GAME 人声模型`、
  `MVSEP 鼓组细分`、`BTC 和弦识别`、`复用已有 GAME 结果`、`起始小节`、`采样率` 收在「高级设置」。
- `导入 .dawproject` 直接选择文件上传并打开。
- 右上角「任务」抽屉显示进度、状态、日志尾、完整日志链接与取消操作；「API」对话框展示服务地址、文档链接、
  Python/CLI 示例与只读状态。
- 重命名对话框同时编辑 `title` 与 `artist`：写入 `meta.json` 并原子重写 `.dawproject` 的 `metadata.xml`，
  列表与当前项目标题立即刷新。
- 删除项目需在危险确认框中确认：永久删除项目目录、暂存目录与终态任务记录；有排队/运行任务时拒绝。

### 编排工作台

**走带条（所有项目视图常驻）**
- 播放/暂停、停止、回到开头、循环；`Space`、`L`、`Home` 快捷键。
- 位置 LCD：`小节.拍`、`HH:MM.s`；速度（BPM）与拍号。
- 监听来源三选一：`原曲`（参考 Mix）、`分轨`（其余音频轨）、`MIDI`（MIDI 轨；优先用预览音频，没有则浏览器合成器）；
  不再提供会叠播分轨与预览的「全部」。
- 主音量滑杆 + `AnalyserNode` 主电平表；时间轴缩放滑杆与「适应窗口」。
- 当前缩放/显示状态：默认按窗口宽度适应全曲；用户手动缩放后保持，窗口 resize 时仅在未手动缩放时自动重新适配。

**编排区**
- 轨道顺序：MIDI 轨在前，音频轨在后；同名声部共用颜色；轨道头显示色条、名称、MIDI/AUDIO 类型、M/S、可聚焦选择。
- 音频轨绘制波形片段（服务端 peaks + canvas），MIDI 轨绘制整曲音符概览；点击轨道或标尺/轨道区定位播放。
- 标尺显示小节/拍与 marker；多拍号、hold/linear 速度段按模型计算；播放头读取 CSS 变量 `--head-w`，隐藏视图
  重渲染后仍对齐。
- 底部编辑器随选中轨道切换：MIDI 轨显示钢琴卷帘/力度轨；音频轨显示片段元数据与波形。
- 右侧检查器：轨道名称/颜色（含当前自定义色）/音量 dB（-∞..+6 dB，后端存线性 0..2）/声像 L/C/R；
  选中音符时显示起始拍、时值拍、音高/力度与 `小节 X · 拍 Y` 位置；工程信息、未渲染/未重建提示。
- 静音 `M` 直接写回工程 `mute`（优先于会话独奏 `S`）；播放中切换静音会重新调度音源；取消静音不会无声。
- 撤销/重做：顶部按钮或 `Ctrl+Z` / `Ctrl+Shift+Z` / `Ctrl+Y`；基于客户端历史栈最多 60 步，切换项目清空。

**钢琴卷帘**
- 键列：旋律轨显示音名（C 标注八度），鼓轨按 GM 鼓件名显示并统一行底色。
- 点击音符选中；双击空白添加（按网格吸附）；拖动移动；右缘拖动调整时值（基于原始时值，不随指针事件累计）；
  力度条上下拖动改力度；方向键左/右微调时间、上/下微调音高（`Shift` 改八度或时值）；`Delete` 删除。
- 网格吸附：1/4、1/8、1/16（默认）、1/32；水平缩放按钮；「量化」按钮按当前网格调用
  `POST .../notes/transform`（`action: quantize`）量化整轨并可撤销/重做；键盘可聚焦网格（`Tab` 聚焦后 `Enter` 选音符）。
- 修改通过 REST 写入 `edits.json` 并更新模型；排序后 index 以服务端返回为准；操作串行队列避免快速按键丢步。

### 复核

- 全量拉取（上限 1000）并显示计数；按声部/类型/严重度筛选；候选拍点改写为与位置列一致的小节/拍坐标。
- 点击行：在编排视图选中对应声部 MIDI 轨并定位播放；没有对应轨时保留后端计算的 `project_time_s`。
- 按钮为「核对 / 忽略」，右上摘要明确写明 `核对仅记录，不改音符`；再次点击激活项可恢复 `open`；
  复核决定仅写入 `analysis/review_decisions.json`，不会修改音符。
- 徽标显示未处理（open）数量。

### 交付

- 分类：工程（`.dawproject`）、MIDI、乐谱（MusicXML/PDF）、预览音频、音频与分轨（含原始音频）、Serum 音色
  （采样文件折叠）、报告、分析数据、日志。
- 文件列表按路径自然排序；音频行提供共享试听播放器；PDF/报告/分析文件提供 `?inline=1` 新标签打开；
  `.dawproject` 只提供下载；产物 URL 对 `.dawproject` 与 `original.*` 均有效。

### 分析

- 顶部事实条：时长、速度、拍号、调性（读取 `key.json`）、段落数、轨道数。
- 侧栏分组：工程 / 节奏与调性 / 和声 / 声部 / 其他，包含合成项 `report.md`。
- 默认打开 `chords.md`；Markdown 渲染为标题/列表/表格，JSON 语法高亮；所有内容先转义，不执行 HTML。

### 响应式与无障碍

- ≥1200px 三区完整（编排 + 钢琴卷帘 + 检查器）；1024px 收紧宽度并保持双栏。
- ≤900px 编排改为纵向滚动，检查器放到编排下方；≤720px 隐藏非必要走带元数据/提示，页面保持无横向溢出。
- 键盘可见焦点、可聚焦轨道头/标签页（方向键切换）、ARIA tab/button 标签；复核行可键盘打开；危险确认按钮使用警示样式。

## 项目模型

`GET /api/projects/{id}` 返回解析并应用编辑叠加层后的模型：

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
  "audio_files": ["audio/bass_preview.wav", "audio/mix.wav"],
  "has_sidecars": true, "analysis_files": [{"name": "audit.json", "size": 1234}],
  "artifacts": [{"kind": "midi", "name": "bass.mid", "path": "midi/bass.mid", "size": 1093, "url": "..."}]
}
```

- 名为 `<NoteTrack> (preview)` 的音频轨标记为 `is_preview` 并挂到对应 MIDI 轨的 `preview_audio_track`；
  前端只显示一个可播放的乐器通道，避免预览与 MIDI 重复发声。
- `role`（drums/bass/vocal/chords）从名称别名推导并随改名保存在编辑叠加层中。
- `meta.json` 的 `title`/`artist` 覆盖工程 metadata 文本；`PATCH /api/projects/{id}` 同步更新两处。
- 没有预览音频的 MIDI 轨在浏览器用 Web Audio 振荡器合成（鼓轨按 `isDrums` 判断，不依赖 MIDI channel 9）。

## 播放引擎

- `GET /api/projects/{id}/audio/{audio_path}` 按需从 `.dawproject` ZIP 解出 `audio/` 下音频到 `.cache/audio/`
  （只读模式改到系统临时目录），支持 HEAD/Range 与正确 MIME。
- `/peaks/{audio_path}?columns=N` 计算 min/max peaks 并缓存；soundfile 失败的格式回退 librosa。
- `/inspect/{audio_path}` 计算文件级指标（`core/audio_metrics.py`）；`/audition/{audio_path}` 输出 16-bit WAV 切片并缓存
  （只读模式缓存写入系统临时目录）。
- 前端每个可听通道 `GainNode -> StereoPanner -> master`，master 经 `AnalyserNode` 到 destination；
  按 tempo 积分（hold/linear）与 clip `Warps` 调度 `AudioBufferSource`，单文件加载失败只跳过该 clip。
- 限制：浏览器把音频完整解码进内存（按监听分组懒加载）；非均匀 `Warps` 暂不通过 `playbackRate` 还原。

## 编辑、撤销与渲染

编辑以 `projects/<id>/edits.json` 保存（单调递增 `revision`），原始 `.dawproject` 作为基线；前端编辑历史栈
在内存中维护，撤销/重做通过同一 REST 接口（轨道 PATCH 或整轨 PUT notes）写回并递增修订号。

| 接口 | 请求体 | 说明 |
|---|---|---|
| `PATCH /api/projects/{id}/tracks/{track_id}` | `{name?, volume?, pan?, mute?, color?}` | 音量 0..2、声像 0..1；未知字段拒绝 |
| `PUT /api/projects/{id}/tracks/{track_id}/notes` | `{notes:[{time,duration,pitch,velocity?,channel?}]}` | 替换整条 MIDI 轨音符（≤5000） |
| `POST /api/projects/{id}/tracks/{track_id}/notes` | `{time,duration,pitch,velocity?,channel?}` | 添加一个音符，返回新 index |
| `PATCH /api/projects/{id}/tracks/{track_id}/notes/{index}` | 任意子集 `{time?,duration?,pitch?,velocity?,channel?}` | 修改排序后 index 对应音符 |
| `DELETE /api/projects/{id}/tracks/{track_id}/notes/{index}` | — | 删除音符 |
| `POST /api/projects/{id}/tracks/{track_id}/notes/transform` | `{action, start_beat?, end_beat?, ...}` | 区间批量编辑 `[start_beat, end_beat)`：`transpose`（`semitones`）、`shift_time`（`delta_beats`）、`scale_velocity`（`factor`/`offset`）、`quantize`（`grid_beats`, `strength`）、`delete_range`（至少一个边界）；返回 `track/changed/revision` |
| `POST /api/projects/{id}/render` | `{targets?: [...], track_ids?: [...]}`（可空） | 见下 |
| `POST /api/projects/{id}/review/decisions` | `{decisions:[{id:"r0", decision:"accepted"|"rejected"|"open"}]}` | 保存复核标记 |

校验：`time >= 0` 有限数、`0 < duration <= 4096`、`pitch` 0..127 整数、`velocity` 0..127、`channel` 0..15；
非 MIDI 轨不能写音符；项目有排队/运行中的任务时修改/渲染/重命名/删除返回 409。编辑写入带锁，
并发追加/修改/删除音符与复核决定不会丢更新。区间变换一次写入只递增一次 revision；`shift_time` 产生负数起点、
`delete_range` 缺少边界、动作带无关参数或未知字段均返回 400。

音频体检与试听：

- `GET /api/projects/{id}/inspect/{audio_path}?start_seconds=&end_seconds=&segment_seconds=1.0`：返回
  `peak_dbfs / rms_dbfs / crest_factor_db / clipped_samples / active_span_seconds / stereo / spectrum_bands / segments`
  （静音字段为 `null`，`active_span_seconds` 以 -60 dBFS 为阈值；声道 ≥2 时含相位相关/宽度/左右平衡；频谱 6 频段）。
- `GET /api/projects/{id}/audition/{audio_path}?start_seconds=&end_seconds=`：返回按秒截取的 16-bit PCM WAV
  （缓存于 `.cache/audition/`，只读模式写入系统临时目录）。
- pipeline 的 `audit.json` 增加 `previews` 段并标记静音/削波 preview；`preview.render` / `synth.render` 遇到全静音输出
  不再返回静默文件（pipeline 回退或记 warning，rebuild 保留旧预览并标记 stale）。

`render` 状态与目标：

- 默认 `targets` 为空 → 重建全部默认目标 `dawproject, preview, midi, musicxml, pdf`，成功后
  `render_state.revision = model.revision`、`needs_render=false`。
- 显式只传子集或空列表 → 仅处理所选目标，未请求的默认目标加入 `stale`，`render_state.partial=true` 并保留
  之前完整渲染的修订号，`needs_render` 保持 true；响应中的 `stale` 列出未更新目标。
- 目标 `serum` / `audit` / `report` 当前不重建，返回 warnings 并标记 stale。

各目标重建内容：

- `dawproject`：修补 `project.xml` 轨道名称/音量/声像/静音/颜色、音符（time/duration/key/vel/channel）、
  音频预览 metadata/warp；改名 MIDI 轨时同步重命名对应预览轨；流式复制其余 ZIP 条目（保留音频与插件 State），
  写临时文件校验后 `os.replace`。
- `preview`：FluidSynth 按预览 clip 本地拍点重建 `audio/<role>_preview.wav`（或对应 clip 安全路径），
  同步更新 sidecar 与 ZIP；FluidSynth 不可用或路径不安全时返回 warning/stale。
- `midi`：重建各角色 `midi/{drums,bass,vocal,chords}.mid`、`*_preview.mid` 与 `Song_instruments.mid`。
- `musicxml` / `pdf`：重建贝斯（TAB）、人声、和弦 MusicXML 并尝试 MuseScore 生成 PDF；鼓谱需要鼓量化器 bars，
  当前跳过并标记 `scores/drums.musicxml` stale。

安全：预览音频只允许写回项目内 `audio/` 相对路径；导入工程中带 `..`、绝对路径或非音频扩展名的 clip 路径在
render 时被忽略并标记 stale；外部 `metadata.xml` 超过 1 MiB 忽略；所有输入校验范围并拒绝未知字段。

## 项目生命周期与任务队列

- `PATCH /api/projects/{id}`：仅接受 `title`/`artist`；原子更新 `meta.json`；重写归档内 `metadata.xml`
  （保留其余 ZIP 条目）；`_check_editable` 拒绝任务运行中的项目；返回 `{project, summary, title, artist}`。
- `DELETE /api/projects/{id}`：有活动任务返回 409；否则删除项目目录、清理该项目的暂存目录和终态 job 记录；
  返回 `{deleted, removed_jobs}`。外部直接打开项目的页面在删除当前项目后会回到首页。
- 项目创建路径：
  - `POST /api/projects` / `/upload`：创建项目目录并提交 `python -m drumscribe.transcribe` 任务（202）。
  - `POST /api/projects/import`：解析上传的 `.dawproject`（≤2 GB；拒绝空轨道/坏 XML/超限条目）并注册（201）。
  - `POST /api/projects/{id}/retranscribe`：用 `meta.json` 记录的原始音频重新运行完整管线（202）；会覆盖产物、
    `edits.json` 与复核决定，界面会先确认；没有原始路径的项目在界面隐藏该按钮。
- 任务队列单 worker 串行；每次运行写入 `_staging/<job_id>/`，成功后才清空旧输出并合并到项目目录；失败/取消
  不留下半成品。每个任务有 `logs/<job_id>.log` 与 `job.log`；取消会终止整个子进程树（Windows `taskkill /T /F`，
  POSIX 进程组 SIGTERM）。任务持久化在 `projects/_jobs.json`（只读模式不写入）。

## API 一览

| 接口 | 说明 |
|---|---|
| `GET /api/health`、`/api/guide`、`/openapi.json`、`/docs` | 健康检查（含 `projects_root`/`read_only`）、机器可读指南、OpenAPI |
| `GET /api/projects` | 项目摘要列表与任务列表 |
| `POST /api/projects`、`/upload`、`/import` | 本地路径扒谱（202）、上传音频扒谱（202）、导入 DAWproject（201） |
| `GET/PATCH/DELETE /api/projects/{id}` | 项目模型；更新标题/艺人；永久删除（活动任务 409） |
| `GET /api/projects/{id}/tracks`、`/dawproject`、`/audio/{path}`、`/peaks/{path}`、`/inspect/{path}`、`/audition/{path}` | 轨道、工程下载、音频流、波形 peaks、客观体检指标、试听 WAV 切片 |
| `GET /api/projects/{id}/analysis[/name]`、`/artifacts`、`/file/{rel}[?inline=1]` | 分析文件、递归产物、文件下载/内联预览；`.dawproject` 产物 `url` 指向 `/dawproject`，`original.*` 可下载 |
| `GET /api/projects/{id}/review`、`POST .../review/decisions` | 复核队列（带 id/decision/project_time_s/actionable=false；决定可带 `note`/`reason`/`source`）与标记保存 |
| `PATCH .../tracks/{tid}`、`PUT/POST/PATCH/DELETE .../tracks/{tid}/notes...`、`POST .../render` | 编辑与重渲染 |
| `GET .../tracks/{tid}/notes`、`POST .../notes/ops` | 过滤读取音符；批量 ops（`replace_range/add/update/delete`，单次 revision） |
| `GET /api/projects/{id}/diagnose`、`/brief` | 诊断（active 审计/模式组/覆盖漏音/review/audit）与 agent 简报 |
| `POST /api/projects/{id}/score` | 反事实评分（bass/vocal/drums，`ops` 或 `candidate_notes`，可选小节范围） |
| `GET /api/projects/{id}/stages`、`POST .../stages/{stage}/run` | 阶段目录与重跑（`params`, `dry_run`；阶段重跑为分部级） |
| `POST /api/projects/{id}/agent`、`.../agent/report`、`.../agent/restore` | 启动 AI 校正 job（独立线程）、写入结构化报告、从备份恢复并重渲染 |
| `POST /api/projects/{id}/retranscribe` | 重新运行完整扒谱（支持与创建相同的 `options`） |
| `GET /api/jobs`、`/api/jobs/{id}`、`/api/jobs/{id}/log`、`POST /api/jobs/{id}/cancel` | 任务列表/状态/完整日志/取消（agent job 不暴露 token） |

`/file/{rel}` 白名单覆盖分析、MIDI、乐谱、Serum、音频、分轨、日志、报告与 `original.*`；不暴露 `meta.json`、
`edits.json`、`render_state.json` 或 `.dawproject`（工程走 `/dawproject`）。`/audio/{path}` 只提供 ZIP 内
`audio/` 下音频扩展名的条目。`?inline=1` 以 `inline` 方式返回 PDF/Markdown/JSON 并设置对应 MIME，默认仍是附件下载。

### MCP

`python -m drumscribe.workbench.mcp [--url http://127.0.0.1:8768]` 以 stdio JSON-RPC 2.0 暴露工作台工具
（`initialize` / `ping` / `tools/list` / `tools/call`；纯标准库，内部复用 `WorkbenchClient`）：`guide`、`list_projects`、
`get_project`、`transcribe`、`wait_job`、`get_review`、`decide_review`（可带 `note`）、`update_project`、`update_track`、
`edit_notes`（区间批量编辑）、`render`、`inspect_audio`、`audition_audio`（把 WAV 写到系统临时目录并返回
`preview_path` 与 `analysis`），以及 AI 校正工具：`get_brief`、`diagnose`、`get_notes`、`apply_note_edits`、`score_edit`、
`list_stages`、`rerun_stage`、`get_analysis`、`finish_agent_session`。危险删除不通过 MCP 暴露，保留 REST / CLI `delete --yes`。

AI 校正 Agent：`options.agent=true`（新建界面默认勾选）会在扒谱任务提交成功后自动创建 `kind="agent"` job；
也可用 `POST /api/projects/{id}/agent` 或界面「AI 校正」手动触发。agent 在独立线程运行、不占单 worker 转录队列，
因此它调用同步 `rerun_stage` / `render` 不会死锁；运行期间外部写请求返回 409，agent 进程通过
`X-Drumscribe-Token` 写入。启动命令读取仓库根目录 gitignored `agent.local.json`（或 `DRUMSCRIBE_AGENT_CMD`，
支持 `command`、`args`、`env` 字段；本机使用 ZCode 桌面版自带的 `ZCode.exe + resources/glm/zcode.cjs`，
通过 `ELECTRON_RUN_AS_NODE=1` 以 Node 模式运行，`--cwd {cwd} --mode yolo --prompt {prompt_text}`），
工作区 `.zcode/config.json` 与用户级 `~/.zcode/cli/config.json` 的 `mcp.servers.drumscribe` 都指向
`python -m drumscribe.workbench.mcp`（继承 `DRUMSCRIBE_WORKBENCH_URL`/`DRUMSCRIBE_AGENT_TOKEN`），
模型登录/密钥沿用用户级 ZCode 配置。
每次会话前备份 `edits.json`、`analysis/*`、`meta.json`、`render_state.json` 到 `.agent_runs/<job>/backup/`；
报告写到 `analysis/agent_report.json` 与 `agent_report.md`，改动日志追加到 `analysis/stage_runs.json`。

扒谱参数（`POST /api/projects` 的 `options`、上传 query 的 `options` JSON、`retranscribe` 的 `options`）统一校验，
未知键/错误类型返回 400：

- 布尔：`drums, bass, vocals, chords, serum, active, pdf, sections, game, mvsep_drumsep, reuse_game, btc, agent`
  （`no_btc` 为 `btc:false` 别名；`agent:true` 触发自动校正）
- 数值/字符串：`start_bar` 1..64（默认 5）、`audio_shift_ms` ±5000、`sample_rate` 0 或 8000..192000、
  `artist` ≤200 字符、`reference_source` 为已存在路径

上传上限：音频 512 MB，DAWproject 2 GB；导入还限制解压后体积/单文件大小并拒绝空工程或无法解析的 XML。

## 测试

- `tests/test_workbench.py`：解析器（轨道/片段/音符/预览映射/hold+linear tempo 积分）、存储（导入、音频解包、
  peaks、递归 artifacts、review 时间换算、路径安全、文件白名单、角色别名、项目标题/艺人更新、删除与活动任务
  409 阻塞、项目归档 metadata 同步）、编辑（track/note CRUD、校验、并发追加/复核不丢更新、持久化、
  edit→render 回读 DAWproject/MIDI/preview、改名保留预览关联/角色、部分渲染 stale 语义、恶意预览路径拒绝）、
  选项校验与 CLI 参数映射、任务队列（成功/失败/日志/持久化、取消杀子进程树、staging 原子提交）、REST API
  （guide/import/analysis/artifacts/inline/review/编辑/render/上传校验/malformed XML 400/只读 403）。
- `tests/test_audio_metrics.py`：音频体检字段（peak/RMS/crest、stereo、频段、分段）、静音/削波、范围校验与 WAV 切片。
- `tests/test_workbench_mcp.py`：MCP 握手、`tools/list`、工具参数到 `WorkbenchClient` 的映射、参数校验/错误、`audition_audio` 预览文件与 stdio 循环。
- `tests/test_agent_tools.py`：坐标换算、反事实评分（bass/drums/chords）、子分轨鼓件区分与 hi-hat 开闭/标签修正、模式组 hybrid 推荐、诊断（active 审计/模式组/覆盖漏音/未转谱分轨）、阶段目录与参数校验。
- `tests/test_workbench.py` 的 `AgentWorkbenchTest`：批量音符 ops、score/diagnose/stages/brief/report API、agent 假 CLI 任务、备份恢复、token 写保护与自动触发。
- `tests/test_workbench.py` 其余：解析器、存储、编辑/渲染、选项与 CLI 映射、任务队列、REST API 等原有覆盖。
- `tests/frontend/workbench.test.cjs`：hold/linear tempo 积分与反算、多拍号变化下的小节/拍计算、复核过滤、
  `snapBeat`、`midiNoteName`、`pianoRollRange`。
- 浏览器端到端（无头 Edge CDP，缓存禁用）：`work/experiments/cdp_workbench_e2e.mjs`（项目/模态/API/任务抽屉、
  1440 布局与播放头、原曲/MIDI 播放、空格与 L、钢琴卷帘选中/双击添加/删除/拖拽移动、检查器 dB/声像/改名/颜色/静音、
  音频片段面板、复核本地化/标记/跳转、交付分组/试听/URL/内联、分析 Markdown/JSON、渲染后播放头对齐、
  1024/390 响应式、0 JS 错误）；`cdp_workbench_regressions.mjs`（resize 不累计、快速方向键、取消静音重排、
  768 检查器、内联预览、键盘选音符）；`cdp_workbench_lifecycle.mjs`（列表/标题栏重命名、键盘打开、检查器/列表删除、
  API 404、危险确认、0 JS 错误）。最终截图位于 `work/experiments/ui_final/`。

## 已知限制

- 复核标记仅记录状态，不自动应用候选音符修改（界面上明确说明）；AI 校正 Agent 通过工具改音符并写报告。
- 阶段重跑接口是分部级的（`drums_fine/drums/bass/vocals/chords/active/sections/key`），会整体替换该轨音符/相关 sidecar；
  局部修复用批量音符编辑。`tempo` 重跑未开放（会使全曲网格/所有声部量化失效），仍用完整 `retranscribe`。
  这些阶段函数按 `pipeline.run` 的检测序列单独实现（不包含 MIDI/乐谱/Serum 导出，导出由 `render` 完成），
  管线分部序列变更时需同步维护并由测试覆盖。
- AI 校正 Agent 只拿到数值证据与分轨指标（`audition_audio` 返回 WAV 路径，仅支持音频输入的模型能真正“听”）。
  未配置 `agent.local.json` / `DRUMSCRIBE_AGENT_CMD` 时 agent job 会失败并在日志/错误字段说明原因。
- 鼓的子分轨评分依赖项目内 `drumsep/`（kick/snare/toms/hh/ride/crash）；没有子分轨时回退四频段 `DrumEvidence`。
  同一子分轨内的细节（snare vs snare_ghost vs cross_stick、ride vs ride_bell）仍视为等价；hi-hat 开/闭用子分轨衰减特征区分。
- 鼓谱重建依赖鼓量化器 bars，当前跳过；`serum`/`audit`/`report` 不在 render 重建范围。
- DAWproject 1.0 无 pitch bend 字段；滑音通过 MIDI 文件中的 RPN/pitchwheel、预览音频与 MusicXML glissando 表达，工程内为 legato 双音。
  工作台 `render` 会从 `analysis/bass.json`（含新扒谱写入的项目坐标 `shift` 与 `slides.details`）回挂滑音：无关编辑后保留，
  目标/源音符被删除或移动超出 1/48 拍时安全丢弃；旧工程（无 `shift`）保持不重建滑音的原有行为。
- 浏览器端非均匀 `Warps` 变速暂不还原；音频解码在内存中完成。
- 无头/静音输出设备下 Web Audio 主电平表可能读不到信号（播放时钟与调度仍可验证）。
