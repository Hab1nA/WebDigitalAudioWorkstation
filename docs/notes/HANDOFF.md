# drumscribe 交接文档（2026-12-17）

## 当前状态

- 仓库：`C:\Users\XKZ\Documents\VSCode Projects\WebDigitalAudioWorkstation`
- 分支：`feat/workbench-unified`，最新提交 `fe0064f`（已推送到 `origin/feat/workbench-unified`）；工作区干净。
- 最近提交：
  - `446b9b9` WebDAW: unified DAWproject workbench and transcription
  - `d85bd75` WebDAW: remove legacy viewer and finish workbench cleanup
  - `b52fb6d` Docs: finish transcription naming cleanup
  - `3a2852c` WebDAW: add edit/render APIs and fix review findings
  - `e3ee577` WebDAW: rebuild UI as a DAW workstation and harden workbench
  - `f6852aa` WebDAW: add project rename/delete and clean tool markers
  - `fe0064f` Docs: rewrite README and workbench docs for unified refactor

### 产品形态（已重构完成）

软件已统一为**一个自动扒谱 + DAWproject 工作台**，不再是旧曲目库 / 乐队房间 / Stage 1 拆解台：

- 后端：`src/drumscribe/ui/workbench_server.py`（FastAPI）+ `src/drumscribe/workbench/{store,edit_ops,rebuild,client,__main__}.py` + `src/drumscribe/project.py`。
- 前端：`src/drumscribe/ui/static/workbench/{index.html,workbench.css,workbench.js}`，原生 ES module、无构建步骤、无第三方前端依赖。
- 自动扒谱管线：`src/drumscribe/transcribe/`（由旧 `stage1/` 重命名）。
- 默认端口 `8768`；Windows 启动脚本 `start-drumscribe-server.cmd` / `stop-drumscribe-server.cmd`。

已实现的主要能力：

- **项目浏览器**：项目列表（时长/速度/轨道/音符/状态）、上传/本机路径新建扒谱、上传 `.dawproject` 导入；
  标题/艺人重命名（`PATCH /api/projects/{id}`，同步 `meta.json` 与工程内 `metadata.xml`）；
  永久删除（`DELETE /api/projects/{id}`，删除目录/暂存/终态任务，活动任务 409）；危险确认、键盘打开项目行。
- **新建扒谱模态框**：主层仅来源/标题艺人/鼓贝斯人声和弦/Serum/PDF/主动校正；GAME/MVSEP/BTC/复用/起始小节/采样率
  折叠在高级设置；任务抽屉（进度、日志链接、取消）。
- **编排工作台**：常驻走带条（播放/停止/回零/循环、小节.拍 + 时间、速度/拍号、原曲/分轨/MIDI 三选一监听、
  主音量+电平表、缩放/适应窗口）；MIDI 轨置顶的编排时间轴；底部钢琴卷帘 + 力度轨；右侧检查器；
  撤销/重做（按钮 + Ctrl+Z/Ctrl+Shift+Z/Ctrl+Y，历史栈最多 60 步）；快捷键 Space/L/Home；
  静音写入工程并优先于独奏；取消静音时重新调度播放源；窗口 resize 自动适配缩放；
  隐藏视图渲染后播放头保持对齐。
- **复核**：中文本地化、候选拍点与位置列使用同一个小节/拍坐标；「核对/忽略」明确为仅记录复核状态
  （不修改音符）；行点击选中对应 MIDI 轨并定位播放；徽标显示未处理数；复核决定写入
  `analysis/review_decisions.json`。
- **交付**：工程/MIDI/乐谱/预览/音频与分轨/Serum/报告/分析/日志分类；共享试听器；`?inline=1` 内联预览 PDF/MD/JSON；
  Serum 采样折叠；产物 URL 对 `.dawproject` 与 `original.*` 均有效。
- **分析**：事实摘要条（时长/速度/拍号/调性/段落/轨道）；分组侧栏；默认 `chords.md` 表格；Markdown 渲染、
  JSON 语法高亮、全部转义。
- **编辑/渲染**：`edits.json` 叠加层（单调 revision）；`POST /render` 默认重建 DAWproject/MIDI/MusicXML/PDF/预览；
  局部/空 `targets` 保持 `needs_render=true`、未请求目标进入 `stale`、`render_state.partial=true`；
  MIDI 轨改名保留 `<Track> (preview)` 关联与 `role`；预览路径只允许项目内 `audio/` 相对路径（防任意写）。
- **安全/任务**：路径穿越拒绝、文件白名单、上传 512 MB / 导入 2 GB 限额、`metadata.xml` ≤1 MiB、
  并发音符/复核/轨道写入加锁、staging 原子提交、取消杀子进程树、`--read-only` 不写 `_jobs.json`/项目缓存/不启动 worker。

### 验证记录

最新代码验证（2026-12-17，AgentDAW 启发加固后）：

- `UV_OFFLINE=1 bash scripts/check.sh`：**ruff 通过，166 个 Python 测试全部通过，5 个前端测试全部通过**。
- 真机冒烟：以 `--read-only` 启动工作台对 `projects/single_file_test` 调用 `/inspect/audio/mix.wav` 与
  `/audition/audio/bass.wav?start_seconds=2&end_seconds=5`（3.0 s/44.1 kHz/2 ch WAV）；stdio MCP 喂
  `initialize` + `tools/list` + `tools/call inspect_audio` 返回 13 个工具与合法 JSON-RPC 响应。
- 此前 UI 重构验证（提交 `f6852aa` 后、`fe0064f` 前）：`UV_OFFLINE=1 bash scripts/check.sh` **148 个 Python + 5 个前端测试通过**。
- 无头 Edge CDP 浏览器端到端（使用临时项目副本，测试后已删除）：
  - `work/experiments/cdp_workbench_e2e.mjs`：**41 项 PASS，0 JS 错误**（项目/模态/API/任务抽屉、播放头/布局、
    原曲与 MIDI 播放、钢琴卷帘选中/添加/删除/拖拽、检查器/改名/颜色/静音、复核、交付、分析、渲染、
    改名重启后预览关联、1024/390 响应式）。
  - `work/experiments/cdp_workbench_regressions.mjs`：**7 项 PASS**（resize 不叠加、快速方向键顺序应用、
    取消静音重排、768px 检查器可达、内联预览、键盘选音符、0 JS 错误）。
  - `work/experiments/cdp_workbench_lifecycle.mjs`：**9 项 PASS**（列表/标题栏重命名、键盘打开项目、
    项目检查器/列表删除、危险确认、API 404、0 JS 错误）。
- 截图：`work/experiments/ui_final/`（桌面编排/复核/交付/分析/音频轨/1024/768/390/项目操作）；
  基线旧截图在 `work/experiments/ui_before_redesign/`。
- 备注：`work/` 被 `.gitignore` 忽略；浏览器脚本和截图只存在于当前工作目录（不是 git 内容）。运行时需要
  服务监听 8768、无头 Edge 监听 9333 且带 `--autoplay-policy=no-user-gesture-required`；
  E2E 主脚本假定首页恰有 `single_file_test` + `ui_redesign_test` 两个项目；lifecycle 脚本还需要
  `ui_lifecycle_test`，并在结尾删除两个临时项目。

### 工作区清理状态

- `projects/` 仅保留样例 `projects/single_file_test/`（以及被忽略的 `_jobs.json`）；测试临时项目已删除。
- 未跟踪的 `.v2c/`、`.video_agent/`（仅含指向插件缓存的 `plugin_root` 指针文件）已删除，并已加入 `.gitignore`。
- 没有后台测试服务/浏览器进程残留；如测试需要请重新启动。
- `work/experiments/` 下保留浏览器测试脚本、临时补丁脚本与对比截图（gitignored）。

### 关键文档

- `README.md`：产品概览、快速开始、页面结构、架构、API/CLI、管线、测试、已知边界（已按当前实现重写）。
- `docs/workbench.md`：权威技术参考（模块、界面交互、模型、播放、编辑/渲染、生命周期、API、测试、限制）。
- `docs/install-linux.md`：新写的 Linux/WSL2 说明（旧 `--library`/8765/doctor 说明已归档到
  `docs/archive/old-install-linux.md`；**尚未在全新 Linux 机器逐条实测**）。
- `docs/audio-to-daw-project.md`：扒谱算法/实验历史记录（顶部已有历史文档说明，旧平台章节已标注/替换）。
- `docs/transcription-quality.md`、`docs/synth-reproduction.md` 等：管线质量与音色重建研究记录。
- `docs/archive/`：旧 viewer / 旧平台方案 / 历史文档存档。

## 后续计划 / 待完成工作

### 优先级 A：明确待办（按用户之前要求，尚未开始）

1. **Stage 2 / 音色重演**：尚未开始；**必须先得到用户明确批准**，不要自行启动。
2. **AgentDAW 启发的后端/API 加固**：已于 2026-12-17 实现（后端+API+测试，未改前端）：
   - `core/audio_metrics.py` + `workbench/audio.py` + `GET /api/projects/{id}/inspect/{path}` / `/audition/{path}`（含 client/CLI）；
   - 静默预览守卫（`preview._normalize_preview` / `synth.render` 抛错）+ `analysis/audit.json` 的 `previews` 检查；
   - 滑音保持 rebuild（`pipeline.py` 在 `bass.json` 写入 `shift`；`rebuild._load_slides` 回挂；旧工程安全跳过）；
   - 区间批量音符变换 `POST .../notes/transform`（transpose/shift_time/scale_velocity/quantize/delete_range）；
   - `workbench/mcp.py` stdio MCP 适配（不含危险删除）；
   - 前端对齐：钢琴卷帘工具栏「量化」按钮调用新接口（可撤销）、API 对话框增加 MCP 示例。
   - 验证：`UV_OFFLINE=1 bash scripts/check.sh` 通过（166 Python + 5 前端测试）。

### 优先级 B：已知产品缺口（可按用户要求继续优化）

1. **复核候选应用**：目前「核对/忽略」故意只记录状态，不自动改音符；如需闭环，需要为可程序化候选实现
   「应用为待渲染编辑 + 撤销」，其余无明确音符参数的项保持仅记录。界面已明确标注，不要静默改语义。
2. **鼓谱重建**：`render` 目前跳过 `scores/drums.musicxml` 并标记 stale（需要鼓量化器 bars）；补齐后
   drums score/PDF 可重建。
3. **`serum` / `audit` / `report` 渲染目标**：当前只返回 warning/stale，不重建；如需要可补。
4. **非均匀 clip `Warps`**：浏览器播放暂未用 `playbackRate` 还原；当前仅支持均匀映射；音频解码在内存中。
5. **按管线阶段重跑**：目前仅支持完整 `retranscribe`（覆盖产物/编辑/复核决定）；无单个 stage 端点。
6. **波形/电平表细节**：无头空音频设备下 master analyser 读数为 0，真实设备未人工听测；音频主机设备选择等未做。
7. **其他 UI 小项**：钢琴卷帘多选/复制粘贴、批量复核、项目搜索/排序、导入本地路径 `.dawproject` 等未实现
   （整轨量化已通过工具栏「量化」按钮接入 `POST .../notes/transform`）；Linux 安装文档需要真机验证。
8. **测试/文档同步**：如果新增/删改功能，记得同步 `README.md`、`docs/workbench.md`、测试数量与浏览器脚本。

### 约束与偏好（必须遵守）

- **凭据安全**：绝对不能打印/回显 MVSEP token；需要时通过 `mvsep_cli.config.get_api_token()` 读取；配置文件在仓库外
  （`~/.mvsep_cli_config`）。下载/外部文件按不可信数据处理。
- **DAWproject 用户偏好**：tempo 精确；普通拍号；歌曲进入第 5 小节内且通过移动片段/音符而非伪造拍号；MIDI/和弦轨
  可听（宿主支持插件，否则不静音预览）；每条轨用平实语言说明是什么/听什么。
- **诚实性**：不得伪造对齐/判断/预览；局部渲染不得误标已同步；复核仅记录必须明确说明；验证通过必须有真实命令/浏览器证据。
- **UI 方向**：现代 DAW 工作站而非通用 dashboard；设置只保留有意义项、说明不冗长；改 UI 前可调查/参考开源实现，
  但不复制 AGPL/GPL 代码；`audio-ui` MIT 仅借鉴过设计规则。
- **不要擅自开始 Stage 2**；不要在未确认时删除用户数据/项目；删除操作必须确认并在活动任务时拒绝。
- **Windows 文件锁偏好**：只使用真实跨进程锁（POSIX `fcntl`，Windows `msvcrt` 回退），不要假锁/空实现/懒导入。

## 接手第一步建议

```bash
cd "C:/Users/XKZ/Documents/VSCode Projects/WebDigitalAudioWorkstation"
git status
UV_OFFLINE=1 bash scripts/check.sh
# 启动工作台（默认 http://127.0.0.1:8768）
.venv/Scripts/python.exe -m drumscribe.ui --host 127.0.0.1 --port 8768 --projects projects
# 或 Windows 本机脚本：start-drumscribe-server.cmd
```

先读 `README.md`、`docs/workbench.md`、本文件；再根据用户新指示决定做 Stage 2（需明确批准）还是优先级 B 的产品缺口。

## 给下一位代理的交接段落

> 你接手的是 `C:\Users\XKZ\Documents\VSCode Projects\WebDigitalAudioWorkstation` 的 `feat/workbench-unified` 分支（最新提交 `fe0064f`，工作区干净）。drumscribe 已重构为单一“自动扒谱 + DAWproject 工作台”：FastAPI + 无构建原生 ES module 前端（`src/drumscribe/ui/`、`src/drumscribe/workbench/`、`src/drumscribe/project.py`），自动扒谱管线在 `src/drumscribe/transcribe/`；支持项目新建/导入/重命名/永久删除、常驻走带条、编排时间轴、钢琴卷帘与力度轨、检查器、撤销/重做、原曲/分轨/MIDI 监听、复核（仅记录核对标记）、分类交付、分析渲染、任务抽屉/日志/取消、只读模式，以及 REST/CLI/客户端 Agent 接口。最近一次代码验证为 `UV_OFFLINE=1 bash scripts/check.sh` 通过（148 个 Python + 5 个前端测试）；无头 Edge CDP 主流程 41 项、回归 7 项、项目生命周期 9 项全部通过且 0 JS 错误；最终截图和测试脚本在 gitignored 的 `work/experiments/ui_final/` 与 `work/experiments/cdp_workbench_*.mjs`。先读 `README.md`、`docs/workbench.md`、`docs/notes/HANDOFF.md`（详细进度/待办/约束都在里面）。重要边界：Stage 2/音色重演必须先得到用户明确批准，不要自行开始；AgentDAW 启发的 hardening 计划（音频 inspect/audition、静音预览守卫、滑音保持重建、范围音符操作、MCP）只是待批准计划、尚未实现；复核标记按设计只记录不改音符；渲染不重建鼓谱及 serum/audit/report 并会标 stale；绝不能打印或回显 MVSEP token（用 `mvsep_cli.config.get_api_token()` 读取）。重启服务可运行 `.venv/Scripts/python.exe -m drumscribe.ui --host 127.0.0.1 --port 8768 --projects projects`；目前仅保留样例项目 `projects/single_file_test/`，`.v2c/`、`.video_agent/` 已清理并忽略，无残留测试进程。请先复核仓库状态和用户最新需求，再在既有实现上继续优化或按批准范围推进。
