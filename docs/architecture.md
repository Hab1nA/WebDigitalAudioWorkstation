# 代码结构（2026-10-23，refactor 第 4 步之后）

项目的骨架是"导入 → 速度图 → 分轨 → DAW 式练习界面"，各乐器的扒谱是挂在上面的**声部**（part）。现在只有鼓一个声部；
接口只留到"第二个声部能接上"为止，没有做通用插件框架。

## 后端（`src/drumscribe/`）

```
core/          歌曲与练习骨架，不认识任何声部
  paths.py       曲目库位置（--library，记在 ~/.config/drumscribe）；模型和开发数据固定在项目目录
  ingest.py      网页导入：检查、转码成 source.flac、song.json
  song.py        歌曲目录：标题、原曲、分轨、当前鼓轨、能否打开
  steps.py       处理步骤（节拍 / 分轨 / 鼓谱识别 / 鼓内分离 / 细分）、算法、steps.json、过期判断
  tempo.py       速度图：拍点、拍号、小节线（有鼓时用鼓拟合）
  grid.py        恒速拟合、拍点网格工具
  editlog.py     编辑日志：速度记录（tempo_edits.json，所有版本共用）+ 当前版本的声部记录（edits.json / versions/<id>.json）；
                 一条撤销历史跨两份记录；版本的新建 / 切换 / 改名 / 删除；声部 register_op 注册自己的操作
  beats.py separate.py   Beat This!、分轨模型
  device.py      模型用哪个设备（cuda / mps / cpu，DRUMSCRIBE_DEVICE），所有模型共用
parts/drums/   鼓声部
  events.py      击打 / 转录的数据结构
  transcribe.py substems.py timbre/   ADTOF、鼓内分离、细分
  revision.py    鼓的编辑操作（注册进 editlog）和重放
  quantize.py export.py               量化、MIDI / MusicXML / LilyPond
  samples.py review.py templates.py gaps.py samebars.py similar.py oneshots.py tempo_hint.py
  view.py        给前端的鼓数据（编辑器行、击打、音符、待确认、谱面）
  importer.py    导入 MIDI / MuseScore 作为版本（按拍对齐）
  api.py         鼓的接口（APIRouter，挂在 /api/songs/<id>/ 下）+ drum_op（/edits 里鼓的操作）
dev/           评测与数据集工具（参考谱、benchmark、音色库训练），只在开发仓库里：程序本身不 import 它，导出的副本里没有；
               依赖是可选安装项 dev（uv sync --extra dev）
ui/
  server.py      核心接口：曲目库、导入、任务、处理步骤、歌曲、音频 / 变速 / 波形 / 频谱、编辑日志
  data.py        拼装：歌曲（core）+ 各声部（parts/*/view.py）；名字从定义它们的模块 import，这里不再转发
  jobs.py        任务队列（重 / 轻两条通道）
  common.py      核心和声部接口共用：找歌曲目录、缓存、变速
cli.py         命令行（开发用，一次跑完整条流水线）
doctor.py      环境自检（python -m drumscribe.doctor），见 docs/install-linux.md
```

依赖方向：`core` 不 import `parts` 和 `ui`（例外：`core/tempo.py` 的恒速拟合吃鼓的击打，`core/grid.py` 只用它的类型，`core/steps.py` 的鼓步骤执行函数）；
`parts/drums` 可以用 `core`，只有它的路由 `api.py` 用 `ui`；`ui` 组装两者。`tests/test_imports.py` 检查这些方向，新的例外要写进那里。

## 前端（`src/drumscribe/ui/static/`，无构建步骤的 ES 模块）

```
core/    app.js（路由、载入、按键）  state.js  timeline.js（编排区、速度轨、音频轨）  audio.js（走带、调音台、变速、节拍器）
         edits.js（编辑日志：提交 / 撤销 / 重做 / 速度与拍号）  score.js  library.js  steps.js process.js（处理面板）
         parts.js（声部列表）
drums/   part.js（鼓声部入口）  lanes.js（鼓 MIDI 轨、卷帘、鼓内子轨）  edit.js（改类别 / 删除 / 选择 / 菜单）
         grid.js（吸附网格、拍位置换算）  clip.js（选中后的编辑：复制粘贴、方向键移动 / 换行、删除）
         kit.js（本曲采样、合成音、A/B）  review.js（待确认）  templates.js（音色模板）  rows.js（编辑器的行、分组、实验开关）
         editor.js（底部编辑器）
```

核心只通过 `core/parts.js` 的 `PARTS` 调用声部（`grep '../drums/' core/*.js` 只有这一处）。钩子都是可选的：

| 钩子 | 核心何时调用 |
|---|---|
| `init()` | 启动时一次（声部自己的控件） |
| `onLoad()` | 一首歌载入后（声部的额外数据） |
| `arrangeLanes()` / `editorLanes()` / `afterLanes()` | 重建编排区 / 编辑器的轨道时 |
| `channels(channel)` | 建调音台通道时 |
| `schedule(s, sB, at)` | 播放排程：声部在歌曲时间 [s, sB) 的声音 |
| `extraBuffers()` | 播放时一起加载的音频（鼓：A/B 的鼓轨） |
| `onKey(e)` | 键盘，先于核心的按键；返回 true 表示已处理 |
| `statusText()` | 状态栏 |
| `beforeEdit()` / `afterEdit(op)` / `beforePayload()` / `afterPayload()` | 编辑日志的一次操作前后 |

## 加一个声部（例如贝斯扒谱）要做什么

1. `core/steps.py` 注册步骤（依赖 `stems`，`part="bass"`），执行函数写出它的结果文件
2. `parts/bass/`：数据结构、编辑操作（`editlog.register_op`）、`view.py` 的数据、`api.py` 的路由（`server.py` 里 `include_router`）
3. `ui/data.py` 的 `song_payload` 拼上它的数据
4. 前端 `static/bass/part.js` 实现需要的钩子，加进 `core/parts.js` 的 `PARTS`

到那时再从鼓里抽公共部分（MIDI 轨的绘制、音符编辑），现在不预先抽象。

## 实验功能开关

编辑器顶栏「实验功能」（默认关，每个浏览器记住）：音色模板轨、找相似（F）、找漏检（G）、相似小节（B 和改完后的提示），
以及它们在待确认清单里的分组。这些来自效果未经证实的实验（`docs/recommend.md`、`docs/misses.md`）。本曲采样 / A/B 不在其中。

## 验证方式（重构时用过的）

- `tests/test_imports.py`：所有 import（包括函数内部的）都能解析
- 14 首真实歌曲的快照（小节、音符、MIDI / MusicXML 哈希、谱面、待确认数）：重构前后逐字节相同
- 真实曲目库 37 个只读接口：重构前后返回相同
- 前端：静态检查"用到但没 import 的名字"；真实歌曲上只读冒烟测试；沙盒里测所有会写数据的操作
