# 接手说明（给下一次会话）

> 2026-10-17 写。先读本文件，再读 [recap.md](recap.md)（进度、实验结论、待办），需要细节时再看 `docs/`。

## 用户与协作方式

- 用户是鼓手，自己扒 JPop / JRock 的鼓谱（MuseScore），用中文交流。最终产物优先级：**打印用鼓谱 PDF > MIDI / Guitar Pro**
- 用户会用网页界面练习（循环、变速、节拍器），也用它校对识别结果；对 UI 手感敏感，喜欢 DAW（Studio One）式交互
- 工作方式：先做小实验拿数据，再改流水线；结论要有证据（用用户的手扒谱 / 音频证据），失败的方案也记录在 `docs/`
- 大方向变化前先和用户讨论；用户说"直接做"时就做。用户的音乐判断（如"开闭镲要曲内相对判断"、"鬼音不会这么满"）通常是对的，值得用数据验证
- 用户的手扒谱不保证 100% 对，但符合鼓手演奏逻辑；SUNFADED 已换成修订版（旧版 `score.v1.mscz`）
- 术语：用户说的"边击" = cross stick（GM 37）；rim shot 很少用、不单独标

## 仓库约定

- 项目根：`/Users/andy/dev/python/drum-transcriber`（git，无远端）。提交信息末尾加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`
- 网格改动（`grid.py`、`grid_benchmark.py`、`tests/`，用户让另一个 coding agent 写的）已于 2026-10-17 审阅并提交；9 首对比见 `docs/grid-benchmark.md`
- 测试：`.venv/bin/python -m unittest discover -s tests -v`
- `dataset/songs/`（音频 + mscz）、`work/`、`data/` 不进 git

## 环境

- Python 3.11 + uv：`.venv/bin/python`（或 `uv run`）；有时 `uv run` 会卡住，直接用 `.venv/bin/...`
- 外部工具：LilyPond（PDF）、Rubber Band 4（变速，`rubberband -3`）、ffmpeg、MuseScore 4 CLI
  （`/Applications/MuseScore 4.app/Contents/MacOS/mscore`，导出后退出时会崩溃但文件是好的）
- 模型：BS-RoFormer-SW / MDX23C-DrumSep 权重在 `~/.cache/audio-separator/`；Beat This! 权重在 torch hub 缓存
- Mac M3，分轨 + 鼓内部分离 ~10 分钟 / 首

## 常用命令

```bash
cd /Users/andy/dev/python/drum-transcriber
.venv/bin/drumscribe "song.flac"                     # 全流程 → work/<歌>/
.venv/bin/python -m drumscribe.ui                    # 界面 http://127.0.0.1:8765（--host 0.0.0.0：局域网可访问）
.venv/bin/python -m drumscribe.ui --library /Volumes/硬盘/曲目库   # 曲目库换位置（会被记住；--library default 回到 work/）
DRUMSCRIBE_LIBRARY=/某目录 XDG_CONFIG_HOME=/临时目录 .venv/bin/python -m drumscribe.ui --port 8767   # 沙盒：不记住、不碰用户的配置
.venv/bin/python -m drumscribe.dev.benchmark             # 9 首评测 → docs/benchmark-report.md
.venv/bin/python -m drumscribe.parts.drums.timbre.fine loso      # 镲片 / 嗵鼓细分留一首验证
.venv/bin/python experiments/labels/compare_versions.py <id> <旧谱> <新谱>   # 标注版本对比
```

- 浏览器面板：`/Users/andy/dev/python/.claude/launch.json` 里的 `drumscribe-viewer`（端口 8765）；
  改了 Python 要重启服务，改了前端刷新即可（用户自己的浏览器需 ⌘⇧R）
- 测试界面：控制台 `window.__drumscribe` 是内部状态；`window.__dsDebug = []` 记录节拍器排程。
  面板隐藏时 requestAnimationFrame 会暂停，电平表 / 重绘类测试要在面板可见时做；单次 JS 执行上限 45 s

## 关键代码位置

结构总览见 `docs/architecture.md`（2026-10-23 按 core / parts/drums / dev 重排，前端按 core / drums 分目录）。

| 模块 | 作用 |
|---|---|
| `core/paths.py` | 曲目库位置（`--library` / `DRUMSCRIBE_LIBRARY` / `DRUMSCRIBE_ROOT`/work / `~/.config/drumscribe/config.json` / 项目的 `work/`）；模型 `data/` 和开发数据固定在项目目录；外置硬盘没接上时拒绝启动 |
| `core/ingest.py` | 网页导入：上传即检查（ffprobe、时长 5 秒 ~ 12 分钟、静音、磁盘），转成 `work/<id>/source.flac` + `song.json` + `title.txt` |
| `core/song.py` | 歌曲目录：标题、原曲、分轨（按当前分轨算法）、当前鼓轨 `drum_stem`、能否打开 |
| `core/steps.py` | 处理步骤：节拍 / 分轨 / 鼓谱识别 / 鼓内分离 / 细分，每步的算法、执行（`python -m drumscribe.core.steps run`）、`steps.json` 状态与过期判断 |
| `core/tempo.py` | 速度图：`beats.json`（跟踪拍点）+ ×2 / ÷2 / 小节线 / 拍号编辑 → 整首歌的拍点和小节线；有鼓时用鼓拟合，没鼓时用拍点拟合 |
| `core/editlog.py` | 编辑日志：`tempo_edits.json`（速度 / 小节线 / 拍号，所有版本共用）+ 当前版本的鼓谱修改（主版本 `edits.json`，其他 `versions/<id>.json`，`versions.json` 记当前版本）；撤销 / 重做是跨两份记录的一条历史；旧格式读取时在内存里拆开，第一次修改时才拆分并备份为 `edits.json.pre-versions` |
| `parts/drums/revision.py` | 鼓的编辑操作（add / delete / move / label(teach) / batch / review）和重放；修订版 = 原始 + 重放 + 本曲重分类 |
| `parts/drums/export.py` | MIDI / LilyPond / MusicXML（记法照用户的 MuseScore 鼓组） |
| `parts/drums/samples.py` | 本曲专用重分类（家族：snare / tom / hihat / cymbal；"其他"类保护未标的标签） |
| `parts/drums/templates.py` | 本曲模板 NMFD、存疑 / 可能漏报提示（实验功能） |
| `parts/drums/oneshots.py` | 本曲采样：每类挑样本，界面用它播放鼓 MIDI、A/B 对比鼓轨（`docs/oneshots.md`） |
| `parts/drums/review.py` | 待确认清单，决定记为编辑日志的 `review` 操作 |
| `parts/drums/view.py` `api.py` | 给前端的鼓数据；鼓的接口（子路由）和 `/edits` 里鼓的操作 |
| `dev/labels.py` / `dev/analyze.py` | `.mscz` 参考谱导出与评测；`mask` 按小节排除 |
| `ui/data.py` `ui/server.py` `ui/common.py` | 拼装歌曲数据；核心接口（曲目库、导入、任务、处理步骤、音频 / 变速、编辑日志）；共用工具 |
| `ui/jobs.py` | 任务队列：每个处理步骤一个子进程任务；重通道（分轨、鼓内分离）一次一个，轻通道两个；状态存 `work/_tasks.json` |
| `ui/static/core/*.js` | 前端核心：`app.js` 入口、`state.js`、`timeline.js` 编排区、`audio.js` 走带 / 调音台 / 变速 / 节拍器、`edits.js` 编辑日志、`score.js`、`library.js`、`process.js`、`parts.js` 声部列表 |
| `ui/static/drums/*.js` | 鼓声部：`part.js` 入口（钩子）、`lanes.js`、`edit.js`、`kit.js`、`review.js`、`templates.js`、`rows.js`（含实验功能开关）、`editor.js` |

## 界面方向（2026-10-17 与用户讨论，已按此重构）

用户希望界面像 DAW：曲目库（首页，导入 = 后台跑流水线）→ 曲目工作区：编排区（速度轨 + 音频轨 + 鼓 MIDI / 参考谱 MIDI 缩略轨 + 鼓内子轨折叠组，
频谱是每条音频轨可开关的子轨）+ 底部鼓 MIDI 编辑器（卷帘、模板、样本、待确认，编辑相关的开关都在它的顶栏）+ 谱面（Verovio 单行，跟随播放）。
×2 ÷2 / 小节线在速度轨上（双击某一拍设为第一拍）。界面说明见 `docs/viewer.md`。编辑器的具体交互（第 4 项）交给我们设计，
后续可继续往 Drum Editor 方向做：力度条、框选多选、批量改类别、量化显示等。

## 方向调整（2026-10-22）：乐队练习助手 + 谱面编辑，鼓谱是子功能

用户的目标用户是自己乐队的朋友（吉他手也觉得界面本身有用）。新定位：**"自带分轨" + DAW 式练习 / 编辑界面是项目骨架**，
鼓的自动 / 半自动扒谱是其中一个子功能，以后可能加其他乐器。探索性实验收敛：新实验要先说清楚会改变哪个产品决定。
真实编辑日志显示主要工作量是改类别（开 / 闭镲、镲片），待确认清单几乎没用过 → 辅助审查功能先不扩展。

refactor 计划（每步应用都能跑、编辑日志保持兼容）：

0. ~~分轨（人声 / 吉他 / 贝斯 / 键盘 / 其他）作为音轨 + 每轨「伴奏」~~（2026-10-22）
1. ~~歌曲清单 + 网页导入可靠~~（2026-10-22，`ingest.py`、`paths.py`、`ui/jobs.py`；实测与修复见 `docs/import-risks.md`）：
   上传即检查即转码成 `source.flac`、`song.json`、稳定 id、分阶段打开练习、删除 / 重新处理、中断自动继续、数据根目录。
   还没做：目录按 core / parts/drums 重排、导入时可选不扒鼓谱
2. ~~**速度图独立**~~（2026-10-22，`tempo.py`，`docs/tempo-map.md`）：导入第一步写 `beats.json`，几秒后就能打开练习；
   小节覆盖整首歌，没有鼓的歌用拍点拟合恒速；有鼓的 14 首结果逐项不变。`edits.json` 现在是整首歌的编辑日志（速度 + 鼓共用撤销）
   拍号（2026-10-22）：从重拍自动判断 3 / 4 / 5 / 7 拍，速度轨上可手动改（14 首都判为 4；还没有真实 3/4 歌验证）
3. ~~**处理步骤 + 两条通道的任务队列**~~（2026-10-22，`steps.py`、`ui/jobs.py`、`docs/processing.md`）：
   节拍 / 分轨 / 鼓谱识别 / 鼓内分离 / 细分，每步可选算法（高级），`steps.json` 记来源，上游变了下游自动重跑；
   重通道一次一个、轻通道两个并行，前面的步骤跨歌曲优先；分轨默认自动（用户 2026-10-22 定：分轨默认自动、算法选择放高级）
4. ~~代码目录重排 + 前端拆成核心 / 鼓~~（2026-10-23，`docs/architecture.md`）：core / parts/drums / dev；前端 core / drums，核心只通过
   `core/parts.js` 的钩子调用声部；编辑器顶栏「实验功能」开关（默认关：音色模板、找相似、找漏检、相似小节；本曲采样保留）。
   顺带修了第 3 步的一个 bug：换过分轨算法的歌，"作为样本"改类别找不到鼓轨（三处写死了默认鼓轨文件名）。
   节拍算法加 Beat This!（final2）作备选（`docs/processing.md`；官方下载服务器 503，用户从作者镜像下载）
5. 打磨体验和发布（待定：是否改名；乐队用法倾向"你的 Mac 当服务器、朋友用浏览器"）

## 之前的计划（2026-10-17 ~ 10-20，已收尾）


阶段目标：**一首新歌能在工具里完整校完并导出**（验收用 GO MY WAY!!，`work/01 GO MY WAY!! ー藤田ことねCOVERー/`，无参考谱）。

1. ~~**待确认清单**~~（2026-10-17 已做，`review.py` + 界面右侧面板，见 `docs/viewer.md`）；待用户在 GO MY WAY!! 上实际用一遍、看反馈
2. ~~**空白处取样找漏检**~~（2026-10-19 已做，`gaps.py`「找漏检」，见 `docs/misses.md`）；待用户在新歌上实际用
3. ~~**迭代推荐 + 相似段落**~~（2026-10-19：相似小节已做，`samebars.py`；"推荐下一个"模拟后不做，见 `docs/recommend.md`）
4. 2026-10-19：速度倍半提示、编辑器分组、鬼音标签已做（`docs/tempo-toms-ghosts.md`）；嗵鼓：长窗子轨频谱加进本曲模型不胜过现有特征，不接入（同文档嗵鼓一节；时频审计 `docs/time-frequency-audit.md`）。注意：按时间块隔离后，嗵鼓教 8 个/类在 4 首里有 3 首比不教还差，待查

5. 2026-10-19：**本曲采样**（`oneshots.py`，`docs/oneshots.md`）：用歌里自己的鼓声播放鼓 MIDI，A/B 对比鼓轨；踩镲用音色库。用户试听认为效果比预期好。
   下一步（用户方向）：样本和谱面**联合优化**——起音时间、增益、标签 / 有没有这一下都作为可优化的量，和样本一起对子轨的 loss 下降；
   起点是"鼓轨比渲染响得多 → 漏检"这个信号（top-20 里 12–20 个是漏检）和已有的时频掩模拟合（`experiments/oneshots/optimize.py`）

校完一首的操作数 / 用时（"人工修改"栏自动统计）只作参考：用户认为噪声太大（2026-10-19），不作验收指标；功能好坏用各自的证据（建议命中率、找到的漏检、用户逐小节试听）判断。
