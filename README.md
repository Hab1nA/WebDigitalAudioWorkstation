# drumscribe

**自动扒谱 + DAWproject 工作台**：给一首歌（本地路径或上传音频），自动分轨、识别鼓 / 贝斯 / 人声 / 和弦、
生成预览音色与 MIDI / MusicXML / PDF / Serum 音色，并写出 DAWproject；同一套系统里的网页工作台可以直接
打开并播放任意 `.dawproject`，显示编曲时间轴、波形、MIDI 音符、速度/拍号/marker、音量和静音/独奏，同时
提供分析数据、复核队列和 Agent 接口。

## 快速开始

需要 Python 3.11+、[uv](https://docs.astral.sh/uv/) 和 ffmpeg；完整扒谱还需要本机 MVSEP CLI、FluidSynth、
MuseScore 和 Serum 2（依赖见 `pyproject.toml`）。

```bash
uv sync                     # 依赖
uv run python -m drumscribe.ui --projects projects      # 启动工作台，默认 http://127.0.0.1:8768
```

Windows 可直接运行 `start-drumscribe-server.cmd`（端口 8768，项目目录为 `projects/`，并会自动打开浏览器）。

在网页里：

- **项目卡片**：列出 `projects/<id>/` 下的所有项目；点击进入工作台。
- **新建自动扒谱**：上传音频文件（或填本机音频/分轨文件夹路径），前端调用
  `POST /api/projects/upload` / `POST /api/projects`，后台运行 `python -m drumscribe.transcribe`，实时显示任务进度；
  完成后项目自动出现在列表中。
- **导入 DAWproject**：选择任意 `.dawproject` 文件，上传后直接解析并打开（外部导入没有分析 sidecar 也能播放）。
- **工作台**：时间轴（小节/拍/marker，音频片段 + 波形，MIDI 音符）、播放/暂停/停止/循环/定位/缩放、监听分组
  （参考 Mix / 分轨 / 扒谱 MIDI / 全部）、每轨静音/独奏/音量；生成的 `* (preview)` 轨会自动并入对应 MIDI 轨播放
  （没有预览音频的外部工程用内置 Web Audio 合成器发声）。右侧标签页提供分析 JSON 浏览和复核队列（点击条目
  定位并播放）。
- **轨道编辑**：在「轨道编辑」标签页可以调整 MIDI 轨名称/音量/声像/静音、增删改音符（拍点/时值/音高/力度/通道）；保存后点击「重新渲染」即可重建 DAWproject、MIDI、MusicXML/PDF 和预览音频。
- **文件产物**：递归浏览项目目录中的分轨、预览、MIDI、乐谱、Serum 预设/采样、分析文件、报告与日志，可直接试听或下载。
- **下载 DAWproject**：ZIP 内包含完整音频、音符与插件 State；`midi/`、`scores/`、`serum/`、`analysis/`、`report.md` 等 sidecar 保留在项目目录中，可在「文件产物」标签页浏览下载。

## 项目目录

```text
projects/<project-id>/
  Song.dawproject        # 核心 DAWproject（ZIP：project.xml / metadata.xml / audio / plugins）
  meta.json              # 标题、来源、选项、创建时间
  analysis/              # tempo / bass / drums / vocals / chords / audit / active_adjustments / review_queue ...
  midi/ scores/ serum/
  report.md job.log
```

直接把一个 `.dawproject` 放进 `projects/<id>/` 或通过网页导入即可打开；工作台只从 `.dawproject` 解析轨道、
片段、音符、warp、速度和 marker，sidecar 是可选的增强信息。

## Agent / 脚本接口

所有能力都挂在 `http://127.0.0.1:<port>/api` 下，`GET /api/guide` 给出机器可读的接口清单：

| 接口 | 说明 |
|---|---|
| `GET /api/projects` | 项目与后台任务列表 |
| `POST /api/projects` | `{"audio_path": "...", "title": "...", "options": {...}}` 创建项目并自动扒谱 |
| `POST /api/projects/upload?filename=...&title=...&options=...` | 原始音频字节上传并自动扒谱 |
| `POST /api/projects/import?filename=...` | 原始 `.dawproject` 字节导入 |
| `GET /api/projects/{id}` | 解析后的项目模型（tracks / clips / notes / tempo / markers / preview 关联） |
| `GET /api/projects/{id}/dawproject` | 下载工程文件 |
| `GET /api/projects/{id}/audio/{audio_path}` | 工程内音频流 |
| `GET /api/projects/{id}/peaks/{audio_path}` | 波形 peaks JSON |
| `GET /api/projects/{id}/analysis[/name]` | 分析 sidecar 列表 / 内容 |
| `GET /api/projects/{id}/review` | 复核队列（`part/kind/severity` 过滤） |
| `GET /api/projects/{id}/artifacts`、`/file/{rel}` | 递归文件产物（分轨/预览/MIDI/乐谱/Serum/分析/报告/日志）与下载 |
| `PATCH /api/projects/{id}/tracks/{track_id}` | 修改轨道名称/音量/声像/静音/颜色 |
| `PUT/POST/PATCH/DELETE /api/projects/{id}/tracks/{track_id}/notes[/index]` | 替换/添加/修改/删除 MIDI 音符 |
| `POST /api/projects/{id}/render` | 将编辑重渲染为 DAWproject / MIDI / MusicXML+PDF / 预览音频 |
| `POST /api/projects/{id}/review/decisions` | 保存复核项的接受/拒绝决定 |
| `POST /api/projects/{id}/retranscribe` | 用原始音频重新运行完整扒谱（支持 `options`） |
| `GET /api/jobs/{id}/log` | 查看完整任务日志 |
| `GET /api/jobs`、`/api/jobs/{id}`、`POST /api/jobs/{id}/cancel` | 任务进度、日志与取消 |

Python 客户端与 CLI（纯标准库，无额外依赖）：

```python
from drumscribe.workbench import WorkbenchClient

wb = WorkbenchClient("http://127.0.0.1:8768")
job = wb.create_project("path/to/song.flac")["job"]
wb.wait_job(job["id"])
project = wb.project("Song")
review = wb.review("Song", part="bass", severity="high")
```

```bash
python -m drumscribe.workbench list
python -m drumscribe.workbench show <project_id>
python -m drumscribe.workbench transcribe song.flac --title Song --wait
python -m drumscribe.workbench upload song.flac --wait
python -m drumscribe.workbench import-dawproject Song.dawproject
python -m drumscribe.workbench review <project_id> --part bass
python -m drumscribe.workbench analysis <project_id> [name]
python -m drumscribe.workbench download <project_id> [dest]
python -m drumscribe.workbench edit-track <project_id> <track_id> --patch '{"volume": 0.8}'
python -m drumscribe.workbench set-notes <project_id> <track_id> notes.json
python -m drumscribe.workbench add-note <project_id> <track_id> --note '{"time": 16, "duration": 0.5, "pitch": 36}'
python -m drumscribe.workbench update-note <project_id> <track_id> <index> --patch '{"pitch": 38}'
python -m drumscribe.workbench delete-note <project_id> <track_id> <index>
python -m drumscribe.workbench render <project_id> [--targets dawproject,preview,midi,musicxml,pdf]
python -m drumscribe.workbench review-decide <project_id> <item_id> accepted|rejected|open
python -m drumscribe.workbench file <project_id> <rel_path> [dest]
python -m drumscribe.workbench jobs | job <job_id> | log <job_id> | wait <job_id> | cancel <job_id>
```

`--url` 或 `DRUMSCRIBE_WORKBENCH_URL` 指定服务地址；完整说明见 [docs/workbench.md](docs/workbench.md)。

## 自动扒谱管线

```bash
uv run python -m drumscribe.transcribe <音频文件 | MVSEP 输出目录 | 曲目目录> --out projects/<id> [--title 标题]
```

流程：MVSEP 分轨 → 节拍/拍号（Beat This!）→ 鼓（ADTOF + DrumSep 子轨细化/cross-stick）→ 贝斯（SwiftF0 +
覆盖补全 + 滑音/指法）→ 人声（GAME / SwiftF0）→ 和弦（BTC + chroma Viterbi）→ 主动评估修正
（`active.py`：反事实检查 / 复核队列）→ 预览音频（FluidSynth）→ MusicXML/PDF（MuseScore）→ Serum 2 内嵌 SFZ
patch → `Song.dawproject`。详细设计、指标与实验记录见 [docs/audio-to-daw-project.md](docs/audio-to-daw-project.md)。

## 开发与测试

```bash
scripts/check.sh                                          # ruff + Python 单元测试 + 前端测试
uv run python -m unittest discover -s tests -v
cd src/drumscribe/ui/static/workbench && node --check workbench.js
```

常用环境变量：`DRUMSCRIBE_PROJECTS`（项目根目录）、`DRUMSCRIBE_WORKBENCH_URL`（客户端目标）、
`UV_OFFLINE=1`（离线 uv）。
