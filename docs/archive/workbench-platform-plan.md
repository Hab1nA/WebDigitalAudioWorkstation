# 自动扒谱 × WebDAW：Agent 友好的自动化曲目拆解平台（调查与计划）

日期：2026-12-17　分支：`feat/transcribe-agent-platform`

## 1. 调查结论

**现有 WebDAW（drumscribe viewer）**

- 后端：`src/drumscribe/ui/server.py` 一个 FastAPI 应用；`ui/jobs.py` 用子进程执行 `python -m drumscribe.core.steps run <step> <song>`；
  `ui/data.py` 把 `work/<song>/` 的曲目模型拼成 `song_payload`；`ui/access.py`（登录/只读）、`ui/room.py`（乐队房间）、
  `ui/events.py`（SSE 推送）通过中间件/路由统一接入。
- 前端：`ui/static/index.html` + 原生 ES modules（`ui/static/core/*.js`），无构建步骤；`library.js` 渲染曲目库；
  `body.view-library` 时只显示 `#library`。前端测试是 Node `--test`（`tests/frontend/*.test.cjs`）。
- 曲目库目前只认识 `work/<song>/`（`steps.json` + `source.*` + `stems.*` 的练习曲库），**不认识 自动扒谱 的产物**
  `projects*/<song>/`（`Song.dawproject`、`audio/`、`midi/`、`scores/`、`analysis/`、`serum/`、`report.md`）。

**自动扒谱 产物（已可直接被平台消费）**

- 根目录：`projects/<song>/`、`projects_extra/<song>/`、`projects_new/shenyuan/` 等，均有 `Song.dawproject`。
- 结构化 JSON（`analysis/`）：`tempo.json`（bpm/mode/bars/duration）、`key.json`、`sections.json`、
  `audit.json`（MIDI 合法性、覆盖、可玩性、flags）、`drums.json`（fine labels、substem refine）、
  `bass.json`（raw/quantized notes、active、slides）、`vocals.json`、`chords.json`、
  `active_adjustments.json`（`summary` + `edits`）、`review_queue.json`（`summary` + 348 条/曲的 `items`）、
  `run_options.json`。
- 可直接播放/下载：`audio/*.wav`（mix、stems、4 条 preview；现统一 44.1 kHz）、`midi/*.mid`、
  `scores/*.{musicxml,pdf}`、`report.md`、`Song.dawproject`、`serum/`。

**运行环境**

- 本机 Windows 可直接在仓库 venv 跑 transcribe（`uv run python -m drumscribe.transcribe`），MVSEP CLI / FluidSynth / MuseScore
  本地可用；WebDAW 服务器本身是纯 FastAPI，无 torch 依赖的轻量部署也保留（非处理模式下 transcribe 任务端点返回说明）。

## 2. 目标

把 WebDAW 改造成 **Agent 友好 / 面向 Agent 的自动化曲目拆解平台**：

1. **项目中心**：自动发现 `projects*` 下的全部 自动扒谱 项目，浏览每首歌的完整拆解结果（tempo、调、段落、各轨音符、
   active critic 采纳的修改、复核队列、audit flags、timbre、slides、drum 细分类、sample-rate 自检）。
2. **在线试听/下载**：浏览器直接播放 mix/stems/4 条 preview，按复核项时间点跳转试听；下载 midi/score/dawproject/Serum 文件。
3. **运行新曲目**：在平台上提交音频文件（上传）或本地路径（MVSEP 输出文件夹/单文件/曲库歌曲），后台排队运行 自动扒谱，
   实时显示进度日志，完成后自动出现在项目列表。
4. **Agent API**：稳定、自描述的 REST JSON 接口 + `GET /api/transcribe/guide` 能力指南 + 仓库内 CLI 客户端
   `scripts/transcribe_agent.py`，Agent 可无人值守地：列项目 → 读结构化结果/复核清单 → 提交新任务 → 轮询 → 下载产物。
5. **不破坏现有 WebDAW**：曲目库、练习、乐队房间、鼓谱编辑/导出全部保持原样；遵守 `--read-only` 与远端只读中间件。

## 3. 设计

### 3.1 后端：`src/drumscribe/ui/transcribe_api.py`（APIRouter，挂到 `server.py`）

- 根发现：`DRUMSCRIBE_PROJECTS`（`os.pathsep` 分隔）优先；否则扫描 `<checkout>/work` 下 `transcribe*`（排除
  `*backup*`、`*bench*`）的 `Song.dawproject`（深度 ≤ 2）。项目 id 为相对 `work` 的路径（如 `transcribe/航行日记`）。
  所有路径经 `_project_dir()` 白名单校验（`resolve()` 必须位于允许 root 内，禁止 `..`）。
- 接口：
  - `GET /api/transcribe/guide` — 机器可读指南（能力、端点、字段说明、示例流程）。
  - `GET /api/transcribe/config` — roots、transcribe 可执行环境（python 路径）、read_only、活动任务数。
  - `GET /api/transcribe/projects` — 项目摘要列表（标题、路径、时长、BPM、调、小节数、各部分音符数、review/active 计数、
    audit flags 数、更新时间、是否有音频/乐谱/DAWproject）。
  - `GET /api/transcribe/projects/{pid}` — 详情：元数据、track 说明（what it is / what to listen for）、tempo/sections/key、
    stems/previews/audio 列表（含 URL/采样率/时长）、note 部分（音符数、音域、slides、fine counts、cross-stick）、
    audit、active summary、drums refine、timbre、sample-rate 检查、文件链接。
  - `GET /api/transcribe/projects/{pid}/review?part=&kind=&severity=` — 复核队列（items + summary）。
  - `GET /api/transcribe/projects/{pid}/analysis/{name}` — 白名单分析 JSON（tempo/drums/bass/vocals/chords/audit/
    active_adjustments/review_queue/sections/key/run_options）。
  - `GET /api/transcribe/projects/{pid}/file/{kind}/{name}` — 安全文件下载/播放（audio/midi/scores/serum/report/dawproject；
    `name` 仅文件名，不允许子路径）。
  - `POST /api/transcribe/jobs` — `{source?: str, title?, options?: {drums,bass,vocals,chords,active,serum,pdf,start_bar,sample_rate}, root?: str}`；
    `source` 可为绝对路径/仓库相对路径的音频文件或 MVSEP 输出目录；输出到 `<root>/<title>/`。
  - `POST /api/transcribe/upload?filename=...` — 原始二进制上传（音频），保存到 `<root>/_uploads/` 后同 `POST /jobs`。
  - `GET /api/transcribe/jobs` / `GET /api/transcribe/jobs/{id}` — 任务状态、进度（解析日志中的 `[n/7]` 阶段与百分比）、日志尾部、错误。
- 任务执行器（`TranscribeJobs`）：单并发后台线程，`subprocess.Popen([sys.executable, "-m", "drumscribe.transcribe", ...])`，
  `cwd=checkout`，继承环境（`UV_OFFLINE=1` 不需要）；stdout/stderr 写入 `<out>/_transcribe_run.log` 并在内存保留尾部；
  任务列表持久化 `<root>/_transcribe_jobs.json`；完成后 `events.publish({"type": "transcribe_jobs", ...})` 通知前端。
  `--read-only` 或远端写保护由现有中间件拦截。
- 现有 `ui/server.py` 只加 `app.include_router(transcribe_api.router)` + `transcribe_api.lifespan_start()`（启动时加载未完成任务状态；
  不做自动重启，失败/中断标为 interrupted）。

### 3.2 前端：`static/core/transcribe.js` + `#transcribe` 面板

- `index.html` 增加 `<section id="transcribe" hidden></section>`；`style.css` 增加 `body.view-transcribe` 规则（同 view-library）。
- `library.js` 的 `.libhead` 增加按钮「自动扒谱 拆解台」→ `location.hash = "transcribe"`；`app.js` `route()` 支持 `#transcribe`
  （`showWorkbench()`，隐藏 library/workspace）；`library.js` 的 `showLibrary` 时隐藏 transcribe。
- `transcribe.js` 纯原生 JS，无依赖：
  - 项目列表（卡片：标题、BPM/调/时长/小节、四轨音符数、active edits、review 数、flags、更新时间）；
  - 项目工作台：
    - 概览：元数据、section 跳转、track 说明、warnings/audit flags、sample-rate 自检、下载 DAWproject/report/MIDI/乐谱；
    - 音轨：每轨 `<audio controls>`（Mix、stems、4 previews）+ 下载链接 + 音符统计（含 slides、cross_stick、fine counts）；
    - 待复核：按 part/kind/severity 过滤；表格显示 bar/beat/time/pitch/current/candidates/reason/evidence/severity；
      点击行用对应 part 音频（bass→bass.wav 等）从 `time_s` 开始播放；
    - 分析：选择 JSON 文件格式化查看 + 下载；
    - 运行：表单（source 路径或上传文件、选项）+ 任务队列（状态/进度/日志），2s 轮询（任务运行时）。
- 不触碰现有练习界面/乐队房间/鼓编辑器逻辑；现有前端测试继续通过，另加 Node 测试覆盖纯函数（JSON 转义/格式化、
  review 过滤）或直接语法检查。

### 3.3 Agent 客户端：`scripts/transcribe_agent.py`

- 标准库 `urllib` 的轻量 CLI：`list`、`show <pid>`、`review <pid>`、`run <source>`、`jobs`、`download <pid> <kind> <name>`，
  默认 `http://127.0.0.1:8765`（`--server` 或 `DRUMSCRIBE_UI_URL` 可改）。供 Agent/脚本直接调用平台。

## 4. 验证计划

1. 单元测试 `tests/test_transcribe_platform.py`：用 `tmp_path` 造 transcribe 项目（最小 `Song.dawproject` + analysis JSON +
   audio），FastAPI `TestClient` 测试列表/详情/复核过滤/文件下载/路径穿越拒绝/只读/任务创建与日志状态；mock 掉子进程执行。
2. 真实服务器冒烟：启动 `uv run python -m drumscribe.ui --port 8768`，用 `scripts/transcribe_agent.py` 对现有
   `projects/航行日记` 做 list/show/review/download 并启动一次小任务（`--no-pdf --no-active` 或复用缓存），核对。
3. 前端：`node --test tests/frontend/*.test.cjs` 全绿；手动/无头检查 `#transcribe` 视图 DOM 渲染（可选 node 测试纯函数）。
4. `scripts/check.sh`（ruff + Python tests + frontend tests）全通过；更新 `docs/` 与 README、记忆。

## 5. 实现状态（2026-12-17，已完成）

- 后端：`src/drumscribe/ui/transcribe_api.py`（路由挂载于 `ui/server.py`）；`tests/test_transcribe_platform.py` 7 项。
- 前端：`ui/static/core/transcribe.js` + `index.html` `#transcribe` + `style.css` + `library.js` 入口 + `app.js`
  路由/初始化；`tests/frontend/transcribe.test.cjs` 2 项。Headless Edge（CDP）实测列表/详情/音轨/待复核/分析/运行
  全部标签页，0 控制台错误。
- Agent 客户端：`scripts/transcribe_agent.py`（标准库），已对本地 viewer 做 list/show/review/download/错误路径实测。
- 文档：README「自动扒谱 拆解台」、`docs/audio-to-daw-project.md` §12.23。
- 注意：viewer 启动时若曲库（`~/.config/drumscribe/config.json`）里有未完成的练习库处理任务，`ui/jobs.py`
  会继续执行；仅测试 自动扒谱 平台时用 `--library <临时空目录>` 启动即可隔离。
