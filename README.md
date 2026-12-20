# drumscribe

**音频 → 可播放、可编辑 DAWproject 的自动扒谱工作台。**

给一首歌（上传音频、本机文件或分轨文件夹），drumscribe 会分轨、识别鼓 / 贝斯 / 人声 / 和弦，
生成 MIDI、乐谱、预览音色与 Serum 音色，并写出一个 `.dawproject` 工程；同一个网页工作台可以直接
打开、播放、检查、编辑、复核并重新导出任意 `.dawproject`（自动生成的或外部导入的）。

整套系统只有 **Python 后端 + 无构建步骤的原生 ES module 前端**，没有第三方前端框架或构建链。

## 功能概览

- **项目浏览器**：列出 `projects/<id>/` 项目，显示时长、速度、轨道数、音符数与任务状态；支持上传/本机路径新建扒谱、
  上传 `.dawproject` 导入；每行和项目标题旁可编辑标题/艺人，每行与项目检查器可永久删除项目。
- **新建扒谱**：在模态框里选择来源（上传音频 / 本机路径）、填写标题/艺人、勾选鼓/贝斯/人声/和弦以及
  Serum 音色/PDF 乐谱/主动校正/AI 自动校正；模型、段落、采样率等内部选项收在「高级设置」。提交后在「任务」抽屉查看进度、
  完整日志和取消。
- **AI 自动校正 Agent**：扒谱完成后可自动拉起本机 ZCode CLI 会话（`options.agent=true`，新建模态默认勾选；
  也可在项目检查器点「AI 校正」手动触发）。Agent 通过 MCP 工具诊断全曲（review 队列、active 已做修改审计、
  相似小节不一致、覆盖漏音）、用 `score_edit` 做反事实验证、批量改音符或用 `rerun_stage` 调整参数重跑单个管线阶段，
  最后写 `analysis/agent_report.{json,md}`。鼓轨评分优先使用项目 `drumsep/` 子分轨（kick/snare/toms/hh/ride/crash）
  与 hi-hat 开闭衰减特征区分同族鼓件，模式组提供证据支持的 hybrid 推荐与缺失起音候选鼓件/GM 音高。本地命令配置在
  gitignored 的 `agent.local.json` 或 `DRUMSCRIBE_AGENT_CMD`（不复制模型密钥，沿用用户级 ZCode 登录/配置）。
- **鼓轨多标签起音模型（v6）**：ADTOF 低阈值候选起音（训练/reference scale 0.30，生产推理候选 gate 0.20）+ 563 维音频特征（DrumSep 子轨校准/占比/存在性门控、逐子轨与全鼓轨谱形状/音色（起音-主体-尾部）、全鼓轨频带、衰减/高频）+ 5 维 ADTOF 激活，ExtraTrees 12 类独立二分类（700 棵、`max_features=0.7`、`log_loss`、`balanced_subsample`）支持同一拍同时 kick/hi-hat/crash 等；可演奏约束 + 物理空组门控 + crash/hh_open 强起音补偿 + 概率上下文消歧（crash/ride、tom_mid/tom_low、snare/snare_ghost） + 同类 40 ms NMS 去重；kick/snare 使用不依赖对应子轨名称特征的鲁棒模型（应对子轨缺失/串扰）；最终模型主体只用 MDBDrums 原始候选行训练，全混音缓存仅用于 orig+fullmix 联合阈值校准（`--threshold-domain combined`）；2026-12-20 起 `ride` 分类器额外使用 16 首 Enchor 日系/动漫/重型 fan chart 的候选行增广（仅替换 ride 类，其余 11 类/阈值不变；详见 `docs/drum-transcription.md` §4.10），无模型或无完整子轨时自动回退旧细分流程。训练与 MDBDrums/留出全混音/ENST/IDMT 评测说明见 [docs/drum-transcription.md](docs/drum-transcription.md)。
- **编排工作台**：
  - 常驻走带条：播放/停止/回零/循环、小节.拍与时间 LCD、速度/拍号、监听来源（原曲 / 分轨 / MIDI）、
    主音量与电平表、时间轴缩放/适应窗口。
  - 时间轴：小节/拍标尺、段落 marker、音频波形片段、MIDI 音符概览；MIDI 轨置顶、同名声部同色、轨道头静音/独奏。
  - 钢琴卷帘：钢琴键/鼓件名、力度轨、点击选中、双击添加、拖动移动、右缘改时值、力度条拖动、方向键微调、
    Delete 删除、按当前网格量化整轨、网格吸附、缩放；支持键盘聚焦网格后用 Enter/方向键选音符。
  - 检查器：轨道名称/颜色/音量（dB）/声像（L/C/R）；所选音符的起始拍/时值拍/音高/力度与小节·拍位置；
    工程信息、未渲染/未重建提示、重新扒谱与删除项目入口。
  - 快捷键：`Space` 播放/暂停、`L` 循环、`Home` 回零、`Ctrl+Z` / `Ctrl+Shift+Z` / `Ctrl+Y` 撤销重做轨道与音符编辑。
- **复核**：按声部/类型/严重度筛选；点击行自动选中对应 MIDI 轨并定位播放；「核对/忽略」只保存复核标记
  （不自动修改音符），按钮与摘要均明确标注；徽标显示未处理数量。
- **交付**：按类别（工程 / MIDI / 乐谱 / 预览音频 / 音频与分轨 / Serum 音色 / 报告 / 分析数据 / 日志）浏览产物；
  音频共享播放器试听，PDF/Markdown/JSON 支持 `?inline=1` 内联打开或下载；Serum 采样折叠显示。
- **分析**：顶部展示时长、速度、拍号、调性、段落、轨道摘要；侧栏分组展示报告与原始 JSON/Markdown
  （Markdown 渲染为表格/列表，JSON 语法高亮，全部内容先转义）。
- **编辑与渲染**：修改以 `edits.json` 叠加层保存；顶部「渲染更改」重建 `.dawproject`、MIDI、乐谱/PDF 与预览音频，
  未重建项与警告显示在检查器；局部渲染不会误标为已同步。
- **项目生命周期**：创建、上传、导入、标题/艺人编辑、重新扒谱、永久删除；有活动任务时禁止修改/删除/渲染（409）。
- **Agent / 脚本接口**：完整 REST API、`/api/guide`、`/openapi.json`、`/docs`、纯标准库 `WorkbenchClient`、
  `python -m drumscribe.workbench` CLI、stdio MCP 适配层（`python -m drumscribe.workbench.mcp`），以及页面右上角的「API」参考对话框；
  音频文件可做客观体检（peak/RMS/crest/削波/立体声/频段/分段）与按秒 WAV 试听切片，MIDI 轨支持区间批量编辑。
- **安全与只读**：默认只监听本机；路径/白名单/大小限制；`--read-only` 下界面与 API 都禁用写操作，且不修改项目目录。

## 快速开始

需要 Python 3.11+、[uv](https://docs.astral.sh/uv/) 和 `ffmpeg`。完整扒谱还需要：

- MVSEP CLI（`mvsep_cli`，token 配置在仓库外，如 `~/.mvsep_cli_config`）用于分层分轨；
- FluidSynth + SoundFont（生成预览音频，缺失时保留旧预览/标记 stale）；
- MuseScore 4（可选，导出 PDF 乐谱）；
- Serum 2（可选，在 Cubase 等宿主中打开内嵌 SFZ 的 MIDI 轨；浏览器端使用预览音频或内置合成器）。

```bash
uv sync                                  # 基础依赖
uv sync --extra transcribe               # SwiftF0 / soxr（完整人声/音高扒谱建议安装）
uv run python -m drumscribe.ui --projects projects          # 浏览器模式：http://127.0.0.1:8768
uv run python -m drumscribe.ui.desktop --projects projects  # 桌面窗口模式（WebView2，无需浏览器）
```

Windows 可直接双击 `start-drumscribe-app.cmd` 以桌面窗口启动（基于 pywebview + WebView2，无控制台窗口）；
也可创建快捷方式：目标 `<仓库>\.venv\Scripts\pythonw.exe`，参数 `-m drumscribe.ui.desktop --projects "<仓库>\projects"`，
起始位置 `<仓库>`，图标 `src\drumscribe\ui\static\icon.ico`。若 8768 端口已有工作台服务，窗口会直接连接它，
关闭窗口不会停止该服务；否则窗口自带本地服务，关闭时停止（仍有运行中任务时会先弹出确认）。
需要浏览器/局域网访问时仍可用 `start-drumscribe-server.cmd`（`127.0.0.1:8768`，自动打开浏览器），
`stop-drumscribe-server.cmd` 停止占用 8768 端口的进程。脚本里的仓库路径为本机路径，仓库移动后请相应修改或直接使用上面的命令。

首次启动可以打开样例项目 `projects/single_file_test/`，或点击「新建扒谱」/「导入 `.dawproject`」。

## 网页工作台

### 页面结构

```
首页（项目浏览器）
├─ 项目表格：名称 / 时长 / 速度 / 轨道 / 音符 / 状态 / 编辑与删除
├─ 新建扒谱（模态框：上传或本机路径、标题/艺人、声部、生成项、高级设置）
├─ 导入 .dawproject
├─ 任务抽屉（进度、日志、取消、打开项目）
└─ API 对话框（服务地址、/api/guide /docs /openapi.json、Python/CLI 示例）

项目工作区
├─ 顶栏：返回、项目标题（可编辑）、编排/复核/交付/分析、撤销/重做、导出工程、渲染
├─ 走带条：播放/停止/回零/循环、位置 LCD、速度/拍号、监听分组、主音量/电平表、缩放/适应窗口
├─ 编排：时间轴 + 底部钢琴卷帘/音频片段面板 + 右侧检查器
├─ 复核：筛选栏 + 可键盘操作的复核表 + 核对/忽略标记
├─ 交付：分类侧栏 + 文件列表/试听播放器
└─ 分析：摘要条 + 分组侧栏 + Markdown/JSON 文档视图
```

### 界面设计

- 方向：现代平板仪器工作站——哑光石墨表面、1px 细线分区、单一铜色强调、暖白播放头、等宽/表格式数字读数。
- 无第三方前端依赖；交互与结构规则参考了 `[audio-ui](https://github.com/ouestlabs/audio-ui)`（MIT）的公开设计规则，
  未复制其 React/Tailwind 组件。界面细节见 [docs/workbench.md](docs/workbench.md)。
- 响应式：1024px 桌面双栏；≤900px 时检查器移到编排下方；≤720px 隐藏非必要走带信息并保持页面无横向溢出。

### 项目与文件

```text
projects/<project-id>/
  Song.dawproject        # 核心 DAWproject（ZIP：project.xml / metadata.xml / audio/ / plugins/）
  meta.json              # id、标题、艺人、来源、选项、创建时间
  original.*             # 原始音频（若由上传/本机路径创建）
  analysis/              # tempo / beats / sections / key / bass / drums / vocals / chords / audit /
                         # active_adjustments / review_queue / review_decisions / run_options ...
  audio/                 # 分轨与预览音频（*_preview.wav）
  midi/                  # drums/bass/vocal/chords.mid、*_preview.mid、Song_instruments.mid
  scores/                # MusicXML + PDF（鼓谱不重建，见限制）
  serum/                 # SFZ 音色与采样（serum/samples/）
  drumsep/ mvsep/        # 分离得到的鼓组/分轨音频
  logs/ job.log          # 每个任务日志与最新日志
  report.md              # 本曲报告
  edits.json             # 轨道/音符编辑叠加层（存在编辑时生成）
  render_state.json      # 最近一次渲染的目标/警告/过期状态
  .cache/                # 音频解包与 peaks 缓存（只读模式改写到系统临时目录）
```

直接把 `.dawproject` 放进 `projects/<id>/` 或通过网页导入即可打开；工作台只从工程解析轨道、片段、音符、warp、
速度/拍号和 marker，sidecar 分析文件是可选的增强信息。

## 架构

| 模块 | 作用 |
|---|---|
| `src/drumscribe/project.py` | DAWproject 解析器：ZIP → 统一模型（tempo_points、time_signatures、markers、tracks/clips/notes、preview 关联、total_beats/duration）；hold/linear 速度积分；metadata 读取上限 1 MiB。 |
| `src/drumscribe/workbench/store.py` | 项目存储与生命周期：列表/导入/上传、标题艺人更新、永久删除、job 队列（`_jobs.json`、`_staging/<job_id>/` 原子提交、每任务日志、取消杀进程树）、音频/peaks 缓存、侧车与产物白名单、`edits.json` / `render_state.json`。 |
| `src/drumscribe/workbench/edit_ops.py` | 事务化编辑 API：轨道参数、音符增删改、复核决定、`render()`、局部渲染状态与并发读改写锁；校验所有输入并拒绝未知字段。 |
| `src/drumscribe/workbench/rebuild.py` | 由编辑后的模型重写 `Song.dawproject`（保留原音频/插件条目）、MIDI、MusicXML/PDF、预览 WAV；安全路径校验；未请求目标标记 stale。 |
| `src/drumscribe/ui/workbench_server.py` | FastAPI 应用：REST/OpenAPI、Pydantic 校验、只读中间件、上传/导入大小限制、内联/附件文件响应、静态前端托管。 |
| `src/drumscribe/ui/static/workbench/` | 无构建 ES module 前端（`index.html`、`workbench.css`、`workbench.js`）：项目浏览器、DAW 编排、钢琴卷帘、检查器、复核、交付、分析、任务抽屉与 API 对话框。 |
| `src/drumscribe/workbench/client.py` + `__main__.py` | 纯标准库 HTTP 客户端与 CLI（`python -m drumscribe.workbench` / `drumscribe` / `drumscribe-workbench`）。 |
| `src/drumscribe/transcribe/` | 自动扒谱管线：分轨 → 节拍/拍号 → 鼓/贝斯/人声/和弦 → 主动评估 → 预览/FluidSynth/乐谱/PDF → Serum SFZ → DAWproject。鼓细类使用 `drum_features.py`（563 维音频 + ADTOF 激活）+ `drum_models.py`（`DrumOnsetModel` 多标签 ET / 可演奏约束 / kick+snare 特征掩码）+ `drums_fine.py`（候选起音 0.30/推理 gate 0.20、空组门控、crash/hh_open 强起音补偿、概率上下文消歧、同类 40 ms NMS 去重、回退）；训练脚本 `scripts/train_drum_onset_model.py` 支持 `--criterion/--trees/--max-features/--threshold-domain`（v6 最终配置为 raw-only + log_loss + combined 阈值）。 |
| `src/drumscribe/core/`、`parts/`、`dev/` | 共享音频/乐谱工具、鼓事件与量化、开发基准/评测辅助。 |

完整数据模型、接口语义、渲染与安全细节见 [docs/workbench.md](docs/workbench.md)。

## 编辑与渲染模型

- `.dawproject` 是基线；所有人工/Agent 修改保存在 `projects/<id>/edits.json`（单调递增 `revision`）。
- 编辑后 `needs_render=true`，`POST /api/projects/{id}/render` 重建派生文件并写入 `render_state.json`。
- 默认渲染目标：`dawproject, preview, midi, musicxml, pdf`；显式子集（或空列表）渲染只更新所选目标，
  未请求默认目标进入 `stale`，`render_state.partial=true` 且 `needs_render` 保持 true，直到一次完整渲染。
- MIDI 轨改名时同步重命名对应的 `<Track> (preview)` 轨并在编辑层保留 `role`，预览关联与声部角色不丢失。
- 渲染只允许写回项目内 `audio/` 相对路径；恶意导入的 `../`/绝对路径 clip 路径会被拒绝并标记 stale。
- 音符/复核/轨道写入在存储锁内完成；任务运行期间拒绝并发修改（409）。前端撤销/重做基于客户端历史栈，
  最多 60 步，切换项目时清空。

## Agent / 脚本接口

服务默认地址 `http://127.0.0.1:8768`。`GET /api/guide` 给出机器可读能力清单，`/openapi.json` 与 `/docs` 提供 schema：

| 接口 | 说明 |
|---|---|
| `GET /api/health`、`/api/guide` | 健康检查（含 `projects_root`、`read_only`）与能力清单 |
| `GET /api/projects` | 项目与后台任务列表 |
| `POST /api/projects` | `{"audio_path": "...", "title": "...", "options": {...}}` 创建项目并启动扒谱 |
| `POST /api/projects/upload?filename=...&title=...&options=...` | 原始音频字节（≤512 MB）上传并启动扒谱 |
| `POST /api/projects/import?filename=...` | 原始 `.dawproject` 字节（≤2 GB）导入 |
| `GET /api/projects/{id}` | 应用编辑叠加层后的完整项目模型 |
| `PATCH /api/projects/{id}` | 修改 `title` / `artist`（同步 `meta.json` 与工程 `metadata.xml`） |
| `DELETE /api/projects/{id}` | 永久删除项目目录、暂存与终态 job 记录（活动任务 409） |
| `PATCH /api/projects/{id}/tracks/{track_id}` | 修改轨道 `name/volume/pan/mute/color` |
| `PUT/POST/PATCH/DELETE /api/projects/{id}/tracks/{track_id}/notes[/index]` | 替换 / 添加 / 修改 / 删除音符 |
| `POST /api/projects/{id}/tracks/{track_id}/notes/transform` | 区间批量编辑 `[start_beat, end_beat)`：`transpose` / `shift_time` / `scale_velocity` / `quantize` / `delete_range` |
| `POST /api/projects/{id}/render` | 重渲染（可选 `targets`、`track_ids`） |
| `GET /api/projects/{id}/dawproject` | 下载 `.dawproject` |
| `GET/HEAD /api/projects/{id}/audio/{path}`、`/peaks/{path}` | 工程内音频流（支持 Range）与波形 peaks |
| `GET /api/projects/{id}/inspect/{path}`、`/audition/{path}` | 音频客观体检指标（peak/RMS/crest dBFS、削波、有声区间、立体声、6 频段、分段）与 16-bit WAV 试听切片（`start_seconds`/`end_seconds`） |
| `GET /api/projects/{id}/analysis[/name]` | 分析文件列表 / JSON / Markdown/文本 |
| `GET /api/projects/{id}/review`、`POST .../review/decisions` | 复核队列（`part/kind/severity` 过滤）与核对标记保存（决定可带 `note`/`source`） |
| `GET .../tracks/{tid}/notes`、`POST .../notes/ops` | 过滤读取音符；批量音符操作（`replace_range`/`add`/`update`/`delete`，一次 revision） |
| `GET /api/projects/{id}/diagnose`、`/brief` | AI 诊断：active 修改审计、重复节奏小节不一致+证据、覆盖漏音、review/audit 摘要 |
| `POST /api/projects/{id}/score` | 反事实评分：比较当前与候选音符的音频证据目标值（bass/vocal/drums） |
| `GET /api/projects/{id}/stages`、`POST .../stages/{stage}/run` | 阶段重跑目录与运行（`drums_fine/drums/bass/vocals/chords/active/sections/key`，支持 `dry_run` 与参数覆盖） |
| `POST /api/projects/{id}/agent`、`.../agent/report`、`.../agent/restore` | 启动/记录/回滚 AI 校正任务（独立线程，运行中外部写入 409，agent 用 `X-Drumscribe-Token` 写入） |
| `GET /api/projects/{id}/artifacts`、`/file/{rel}` | 递归产物列表与文件下载；`?inline=1` 内联 PDF/MD/JSON |
| `POST /api/projects/{id}/retranscribe` | 用原始音频重新运行完整扒谱（会覆盖产物、编辑和复核决定） |
| `GET /api/jobs`、`/api/jobs/{id}`、`/api/jobs/{id}/log`、`POST /api/jobs/{id}/cancel` | 任务状态、完整日志与取消子进程树 |

扒谱 `options`（未知键或错误类型返回 400）：

- 布尔：`drums, bass, vocals, chords, serum, active, pdf, sections, game, mvsep_drumsep, reuse_game, btc, agent`
  （`no_btc` 是 `btc:false` 的别名；`agent:true` 在扒谱完成后自动启动 AI 校正任务，新建界面默认勾选）
- 数值/字符串：`start_bar` 1..64（默认 5）、`audio_shift_ms` ±5000、`sample_rate` 0 或 8000..192000、
  `artist` ≤200 字符、`reference_source` 为存在的路径

### Python 客户端

```python
from drumscribe.workbench import WorkbenchClient

wb = WorkbenchClient("http://127.0.0.1:8768")
job = wb.create_project("path/to/song.flac")["job"]
wb.wait_job(job["id"])
project = wb.project("Song")
wb.update_project("Song", title="新标题", artist="艺人")
wb.patch_note("Song", "idTrack72", 0, pitch=38)
wb.transform_notes("Song", "idTrack72", {"action": "quantize", "start_beat": 16, "end_beat": 32, "grid_beats": 0.25})
metrics = wb.inspect_audio("Song", "audio/bass_preview.wav")
wb.render("Song")
review = wb.review("Song", part="bass", severity="high")
wb.delete_project("Song")
```

### CLI

```bash
python -m drumscribe.workbench list
python -m drumscribe.workbench show <project_id>
python -m drumscribe.workbench tracks <project_id>
python -m drumscribe.workbench transcribe song.flac --title Song --options '{"drums": false}' --wait
python -m drumscribe.workbench upload song.flac --title Song --wait
python -m drumscribe.workbench import-dawproject Song.dawproject
python -m drumscribe.workbench rename <project_id> --title "新标题" --artist "艺人"
python -m drumscribe.workbench delete <project_id> --yes
python -m drumscribe.workbench edit-track <project_id> <track_id> --patch '{"volume": 0.8, "pan": 0.7}'
python -m drumscribe.workbench set-notes <project_id> <track_id> notes.json
python -m drumscribe.workbench add-note <project_id> <track_id> --note '{"time": 16, "duration": 0.5, "pitch": 36}'
python -m drumscribe.workbench update-note <project_id> <track_id> <index> --patch '{"pitch": 38}'
python -m drumscribe.workbench delete-note <project_id> <track_id> <index>
python -m drumscribe.workbench transform-notes <project_id> <track_id> --op '{"action": "quantize", "grid_beats": 0.25}'
python -m drumscribe.workbench inspect <project_id> audio/mix.wav --segment-seconds 1
python -m drumscribe.workbench audition <project_id> audio/bass.wav slice.wav --start-seconds 2 --end-seconds 5
python -m drumscribe.workbench render <project_id> [--targets dawproject,preview,midi,musicxml,pdf]
python -m drumscribe.workbench review <project_id> --part bass --severity high
python -m drumscribe.workbench review-decide <project_id> <item_id> accepted|rejected|open
python -m drumscribe.workbench diagnose <project_id> [--part bass] [--bar-start 5 --bar-end 16]
python -m drumscribe.workbench score-edit <project_id> <track_id> --ops-file ops.json
python -m drumscribe.workbench stages <project_id>
python -m drumscribe.workbench stage <project_id> bass --params '{"fill_active_fraction": 0.5}' --dry-run
python -m drumscribe.workbench agent <project_id> [--wait]
python -m drumscribe.workbench agent-restore <project_id> <job_id>
python -m drumscribe.workbench analysis <project_id> [name]
python -m drumscribe.workbench artifacts <project_id>
python -m drumscribe.workbench file <project_id> <rel_path> [dest]
python -m drumscribe.workbench download <project_id> [dest]
python -m drumscribe.workbench retranscribe <project_id> [--options '{...}'] [--wait]
python -m drumscribe.workbench jobs | job <job_id> | log <job_id> | wait <job_id> | cancel <job_id>
```

`--url` 或 `DRUMSCRIBE_WORKBENCH_URL` 指定服务地址，默认 `http://127.0.0.1:8768`；控制台命令 `drumscribe` / `drumscribe-workbench` 与 `python -m drumscribe.workbench` 等价。

### MCP

`python -m drumscribe.workbench.mcp [--url http://127.0.0.1:8768]` 启动纯标准库 stdio MCP 服务，让 MCP 客户端把运行中的工作台当工具调用：
`guide`、`list_projects`、`get_project`、`transcribe`、`wait_job`、`get_review`、`decide_review`、`update_project`、
`update_track`、`edit_notes`（区间批量编辑）、`render`、`inspect_audio`、`audition_audio`（返回可读取的 WAV `preview_path` 与客观指标），
以及 AI 校正工具：`get_brief`、`diagnose`、`get_notes`、`apply_note_edits`、`score_edit`、`list_stages`、`rerun_stage`、
`get_analysis`、`finish_agent_session`。
危险操作 `delete_project` 不通过 MCP 暴露，保留 REST / CLI `delete --yes`。

AI 校正 CLI 启动命令通过在仓库根目录创建 gitignored 的 `agent.local.json` 配置，例如本机 ZCode 桌面版自带 CLI：
`{"command": ["C:\\Program Files\\ZCode\\ZCode.exe", "C:\\Program Files\\ZCode\\resources\\glm\\zcode.cjs",
"--cwd", "{cwd}", "--mode", "yolo", "--no-color", "--prompt", "{prompt_text}"], "env": {"ELECTRON_RUN_AS_NODE": "1"},
"timeout_seconds": 1800}`（占位符 `{prompt_file}`/`{prompt_text}`/`{cwd}`/`{project_id}`；也支持 `DRUMSCRIBE_AGENT_CMD`）。
ZCode 的 `drumscribe` MCP 服务需在用户配置 `~/.zcode/cli/config.json` 的 `mcp.servers` 中声明（command 指向本仓库
`.venv/Scripts/python.exe`，args `["-m","drumscribe.workbench.mcp"]`，由 CLI 进程继承 `DRUMSCRIBE_WORKBENCH_URL`/
`DRUMSCRIBE_AGENT_TOKEN` 环境变量），模型登录/密钥沿用用户已有 ZCode 配置，不复制进仓库。

## 自动扒谱管线

```bash
uv run python -m drumscribe.transcribe <音频文件 | MVSEP 输出目录 | 曲目目录> --out projects/<id> [--title 标题]
```

流程：MVSEP 分层分轨 → 节拍/拍号（Beat This!）→ 鼓（ADTOF + DrumSep 子轨细化/cross-stick）→ 贝斯
（SwiftF0 + 覆盖补全 + 滑音/指法）→ 人声（GAME / SwiftF0）→ 和弦（BTC + chroma Viterbi）→
主动评估修正（反事实检查 / 复核队列）→ 预览音频（FluidSynth）→ MusicXML/PDF（MuseScore）→
Serum 2 内嵌 SFZ patch → `Song.dawproject` 与 sidecar 输出。

详细设计、指标与研究记录见 [docs/audio-to-daw-project.md](docs/audio-to-daw-project.md)（历史研发记录，当前产品说明以
本文与 [docs/workbench.md](docs/workbench.md) 为准）和 [docs/transcription-quality.md](docs/transcription-quality.md)。

## 开发与测试

```bash
UV_OFFLINE=1 bash scripts/check.sh                 # ruff + 全部 Python 单测 + 前端 node 测试
uv run ruff check src tests scripts
uv run python -m unittest discover -s tests -v
node --test tests/frontend/*.test.cjs
```

当前覆盖：**166 个 Python 测试 + 5 个前端测试**，包含解析器、存储/生命周期、并发编辑、局部渲染语义、
音频体检/试听与滑音重建、区间音符编辑、MCP 适配、路径穿越安全、任务队列取消、REST/OpenAPI 与前端纯函数；浏览器端到端脚本在
`work/experiments/cdp_workbench_e2e.mjs`、`cdp_workbench_regressions.mjs`、`cdp_workbench_lifecycle.mjs`
（无头 Edge CDP，覆盖编排/播放/钢琴卷帘/编辑/复核/交付/分析/重命名/删除/响应式），最终截图位于
`work/experiments/ui_final/`。

常用环境变量：

- `DRUMSCRIBE_PROJECTS`：项目根目录（默认仓库下 `projects/`）
- `DRUMSCRIBE_WORKBENCH_URL`：客户端/CLI 目标服务地址（默认 `http://127.0.0.1:8768`）
- `DRUMSCRIBE_READ_ONLY=1` 或 `--read-only`：只读模式
- `DRUMSCRIBE_DEVICE`：`auto` / `cuda` / `mps` / `cpu`（模型设备）
- `DRUMSCRIBE_MSCORE`：MuseScore CLI 路径
- `UV_OFFLINE=1`：离线 uv 运行

## 文档索引

- [docs/workbench.md](docs/workbench.md)：工作台架构、项目模型、播放引擎、编辑/渲染语义、API 参考、测试与限制
- [docs/audio-to-daw-project.md](docs/audio-to-daw-project.md)：自动扒谱路线、模型/音色/制谱的实验记录与指标
- [docs/transcription-quality.md](docs/transcription-quality.md)：扒谱质量与评测方法
- [docs/synth-reproduction.md](docs/synth-reproduction.md)：参考驱动音色重建方法
- [docs/install-linux.md](docs/install-linux.md)：Linux / WSL2（NVIDIA GPU）安装与运行
- [docs/notes/HANDOFF.md](docs/notes/HANDOFF.md)：2026-12-17 会话交接（当前进度、验证记录、后续计划与约束）
- [docs/archive/](docs/archive/)：旧 viewer / 旧平台方案 / 历史记录（仅存档）

## 已知边界

- 复核「核对/忽略」只记录复核状态，不自动应用候选音符修改（界面与文档均明确说明）；AI 校正 Agent 会通过工具修改音符并记录报告。
- AI 校正 Agent 只能读取数值音频证据/分轨指标（`audition_audio` 返回 WAV 路径，仅音频模型能“听”）；阶段重跑是分部级的
  （局部修复走批量音符编辑），`tempo` 重跑未开放（会使全曲网格失效，仍用完整 `retranscribe`）。
- `serum` / `audit` / `report` 不是 `render` 的重建目标，会返回 warning/stale；鼓谱重建需要鼓量化器 bars，
  当前跳过并标记 `scores/drums.musicxml` stale。
- 浏览器按监听分组加载并把音频完整解码进内存；非均匀 clip `Warps` 变速暂不通过 `playbackRate` 还原。
- 完整扒谱依赖本机外部工具（MVSEP CLI、FluidSynth、MuseScore、Serum 2）；缺失时对应步骤会给出 warning/stale。
- 工作台 `render` 从 `analysis/bass.json` 回挂滑音（需要新扒谱写入的 `shift`）；旧工程无 `shift` 时安全跳过，
  重新扒谱后生效；音符被删除/大幅移动后对应滑音会被丢弃。
- 重新运行完整扒谱会覆盖项目产物、手动 `edits.json` 与复核决定；界面在触发前会确认，API 调用方需自行备份。
