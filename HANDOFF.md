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
.venv/bin/python -m drumscribe.ui                    # 界面 http://127.0.0.1:8765
.venv/bin/python -m drumscribe.benchmark             # 9 首评测 → docs/benchmark-report.md
.venv/bin/python -m drumscribe.timbre.fine loso      # 镲片 / 嗵鼓细分留一首验证
.venv/bin/python experiments/labels/compare_versions.py <id> <旧谱> <新谱>   # 标注版本对比
```

- 浏览器面板：`/Users/andy/dev/python/.claude/launch.json` 里的 `drumscribe-viewer`（端口 8765）；
  改了 Python 要重启服务，改了前端刷新即可（用户自己的浏览器需 ⌘⇧R）
- 测试界面：控制台 `window.__drumscribe` 是内部状态；`window.__dsDebug = []` 记录节拍器排程。
  面板隐藏时 requestAnimationFrame 会暂停，电平表 / 重绘类测试要在面板可见时做；单次 JS 执行上限 45 s

## 关键代码位置

| 模块 | 作用 |
|---|---|
| `export.py` | MIDI / LilyPond / MusicXML（记法照用户的 MuseScore 鼓组） |
| `revision.py` | 编辑日志 `work/<歌>/edits.json`：add / delete / move / label(teach) / grid / review；修订版 = 原始 + 重放 + 本曲重分类 |
| `samples.py` | 本曲专用重分类（家族：snare / tom / hihat / cymbal；"其他"类保护未标的标签） |
| `templates.py` | 本曲模板 NMFD、存疑 / 可能漏报提示 |
| `oneshots.py` | 本曲采样：每类挑样本（中值 + 力度层 + 联合音量校准），界面用它播放鼓 MIDI、A/B 对比鼓轨（`docs/oneshots.md`） |
| `review.py` | 待确认清单（存疑 / 可能漏报 / 反拍假镲），决定记为编辑日志的 `review` 操作 |
| `labels.py` / `analyze.py` | `.mscz` 参考谱导出与评测；`mask` 按小节排除 |
| `ui/data.py` `ui/server.py` | 界面数据与接口（`/edits`、`/audio/<src>?rate=`、`/export`、`/score`、`/api/library` …） |
| `ui/jobs.py` | 导入队列：后台逐首跑 `drumscribe.cli`，进度来自 CLI 的阶段输出，状态存 `work/_jobs.json` |
| `ui/static/*.js` | 前端 ES 模块（无构建步骤）：`app.js` 入口（路由、加载、输入）、`state.js` 共享状态、`timeline.js` 各层绘制、`audio.js` 走带 / 调音台 / 变速 / 节拍器、`edit.js` 编辑、`templates.js`、`review.js`、`score.js`、`library.js` 曲目库 |

## 界面方向（2026-10-17 与用户讨论，已按此重构）

用户希望界面像 DAW：曲目库（首页，导入 = 后台跑流水线）→ 曲目工作区：编排区（速度轨 + 音频轨 + 鼓 MIDI / 参考谱 MIDI 缩略轨 + 鼓内子轨折叠组，
频谱是每条音频轨可开关的子轨）+ 底部鼓 MIDI 编辑器（卷帘、模板、样本、待确认，编辑相关的开关都在它的顶栏）+ 谱面（Verovio 单行，跟随播放）。
×2 ÷2 / 小节线在速度轨上（双击某一拍设为第一拍）。界面说明见 `docs/viewer.md`。编辑器的具体交互（第 4 项）交给我们设计，
后续可继续往 Drum Editor 方向做：力度条、框选多选、批量改类别、量化显示等。

## 下一步（用户已同意的计划，按顺序）

阶段目标：**一首新歌能在工具里完整校完并导出**（验收用 GO MY WAY!!，`work/01 GO MY WAY!! ー藤田ことねCOVERー/`，无参考谱）。

1. ~~**待确认清单**~~（2026-10-17 已做，`review.py` + 界面右侧面板，见 `docs/viewer.md`）；待用户在 GO MY WAY!! 上实际用一遍、看反馈
2. ~~**空白处取样找漏检**~~（2026-10-19 已做，`gaps.py`「找漏检」，见 `docs/misses.md`）；待用户在新歌上实际用
3. ~~**迭代推荐 + 相似段落**~~（2026-10-19：相似小节已做，`samebars.py`；"推荐下一个"模拟后不做，见 `docs/recommend.md`）
4. 2026-10-19：速度倍半提示、编辑器分组、鬼音标签已做（`docs/tempo-toms-ghosts.md`）；嗵鼓：长窗子轨频谱加进本曲模型不胜过现有特征，不接入（同文档嗵鼓一节；时频审计 `docs/time-frequency-audit.md`）。注意：按时间块隔离后，嗵鼓教 8 个/类在 4 首里有 3 首比不教还差，待查

5. 2026-10-19：**本曲采样**（`oneshots.py`，`docs/oneshots.md`）：用歌里自己的鼓声播放鼓 MIDI，A/B 对比鼓轨；踩镲用音色库。用户试听认为效果比预期好。
   下一步（用户方向）：样本和谱面**联合优化**——起音时间、增益、标签 / 有没有这一下都作为可优化的量，和样本一起对子轨的 loss 下降；
   起点是"鼓轨比渲染响得多 → 漏检"这个信号（top-20 里 12–20 个是漏检）和已有的时频掩模拟合（`experiments/oneshots/optimize.py`）

校完一首的操作数 / 用时（"人工修改"栏自动统计）只作参考：用户认为噪声太大（2026-10-19），不作验收指标；功能好坏用各自的证据（建议命中率、找到的漏检、用户逐小节试听）判断。
