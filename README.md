# WebDigitalAudioWorkstation

网页版的乐队工作站：导入一首歌，自动分轨（人声 / 吉他 / 贝斯 / 钢琴 / 鼓 / 其他），在 DAW 式的界面里练习
（静音、独奏某一轨，变速不变调，节拍器，循环）；导入 Guitar Pro / MuseScore / MusicXML 乐谱当作声部轨道，
排练时乐队成员在手机上扫码看自己声部的谱、光标跟着播放走（乐队房间）；鼓手还可以自动扒鼓谱，在编辑器里
修改，导出 MIDI / MusicXML / PDF。也能登录或只读部署到公网服务器。

代码里的 Python 包、`drumscribe` 命令和配置目录仍沿用项目原名 **drumscribe**。

## 安装

需要 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。

**macOS（Apple Silicon）**

```bash
brew install uv ffmpeg rubberband lilypond     # lilypond 只用于导出 PDF，可以不装
uv sync
```

**Linux / WSL2（NVIDIA GPU）**：见 [docs/install-linux.md](docs/install-linux.md)。模型默认用 cuda > mps > cpu，
`DRUMSCRIBE_DEVICE=cpu` 可强制用 CPU。

**Windows（原生，服务器 / 查看器）**：用 PowerShell 安装 uv 和 ffmpeg（装完重开终端），再在项目目录同步依赖。
原生 Windows 目前用于启动服务、看谱、播放、乐队房间和 `/api/room/*`；分轨、扒谱等重处理仍在 macOS / Linux
（或 WSL2）上跑，处理好的曲库拷到 Windows。

```powershell
winget install --id astral-sh.uv -e
winget install Gyan.FFmpeg
uv sync                                    # 完整处理链（含 torch，下载较大）
```

启动服务，同机的 CubeSetlistManager 或浏览器访问 `http://127.0.0.1:8768`：

```powershell
uv run python -m drumscribe.ui --host 127.0.0.1 --port 8768 --library "D:\曲目库"
```

- `--port` 默认是 8765，按 CubeSetlistManager 里配置的地址改；`--library` 换成实际曲库文件夹（会被记住）。
- 局域网里的手机、平板要连乐队房间时，用 `--host 0.0.0.0`，并在 Windows 防火墙里放行该端口。
- `steps.json` 的文件锁在 Windows 上用标准库 `msvcrt`，和 macOS / Linux 的 `flock` 一样是跨进程互斥。
- 变速不变调要 Rubber Band 3.0+ 的 `rubberband.exe` 在 `PATH` 里；没有时服务照常，只有变速会报错。
  `uv run python -m drumscribe.doctor` 能看缺什么，但它给的安装命令是 macOS / Linux 的。
- 只当服务器、不想装 torch：用 `scripts/export_server.py` 生成的轻量副本（无 torch，可在处理曲库的机器上
  生成），启动命令相同。

装好后先跑一次环境自检，它会列出缺什么、怎么补：

```bash
uv run python -m drumscribe.doctor
```

模型权重都在第一次处理歌曲时自动下载：分轨模型约 1.1 GB（`~/.cache/audio-separator`）、节拍模型
Beat This!（`~/.cache/torch/hub/checkpoints/beat_this-final0.ckpt`）。Beat This! 的官方服务器
2026-10-22 起一度不可用，2026-10-27 已恢复（https://github.com/CPJKU/beat_this/issues/20 ）；
若自动下载又失败，按该 issue 里的镜像手动下载、保存成上面的文件名，`doctor` 会核对校验和
（文件名与 sha256 见 [docs/install-linux.md](docs/install-linux.md)）。

## 使用

```bash
uv run python -m drumscribe.ui                      # 打开 http://127.0.0.1:8765
uv run python -m drumscribe.ui --library ~/曲目库     # 曲目库放到别处（会被记住；--library default 回到默认位置）
uv run python -m drumscribe.ui --host 0.0.0.0        # 乐队房间：同一网络里的手机 / 平板能打开
uv run drumscribe "song.flac"                       # 不开网页，直接跑完整流水线
```

在网页上「导入」一首歌（mp3 / m4a / flac / wav / ogg / aiff，5 秒 ~ 12 分钟）。拍点几十秒就好，可以先练；
分轨和鼓谱在后台排队处理，顶栏的「⚙ 处理」可以看进度。界面的详细说明见 [docs/viewer.md](docs/viewer.md)。

**曲目存在哪里**：默认 `~/Music/drumscribe`（没有 `~/Music` 时是 `~/drumscribe`；检出目录下已有 `work/` 时用它），
不在程序文件夹里。换成新版本的程序时直接用新文件夹启动，歌曲和编辑都还在。

### 声部与乐谱

- **调音台**：分轨出的每条音轨静音 / 独奏；变速不变调（Rubber Band R3 / R2，4 核以下自动用快的）；节拍器；循环。
- **扒鼓谱**：鼓谱在后台自动生成，鼓格子编辑器里人工修正，每一步改动都进撤销历史；同一首歌可以有多份谱子
  （版本），也可以把 `.mid` / MuseScore 文件导入成新版本对照。导出 tempo-map MIDI / MusicXML / LilyPond PDF。
- **导入乐谱**：Guitar Pro（`.gp` `.gpx` `.gp3` `.gp4` `.gp5` `.gtp`）/ MuseScore（`.mscz` `.mscx`）/
  MusicXML（`.musicxml` `.xml` `.mxl`），每个声部一条轨道、各自有版本（Guitar Pro / MuseScore 文件要装
  MuseScore 4 转换）。贝斯谱支持闷音、连音、滑弦、slap / pop 等标记。乐谱轨只读，鼓轨可编辑。

### 乐队房间与演出

- **乐队房间**（[docs/band-room.md](docs/band-room.md)）：master 在工作区里放歌，乐队其他人扫码
  （`http://<这台电脑>:8765/follow`）在手机 / 平板上看**自己声部**的谱，光标经 WebSocket + 时钟同步同时走。
  排版引擎 Verovio 在后台线程渲染，支持全屏。
- **演出模式**：每首歌一个起点小节；播放前可加 0 / 1 / 2 小节预备拍；可以从 setlist 应用发外部起播信号，
  报数后从这首歌的起点小节开始。

### Stage 1 拆解台（Agent 友好的自动扒谱平台）

曲目库页的「Stage 1 拆解台」按钮（或打开 `/#stage1`）进入自动拆谱工作台，自动发现 `work/stage1*` 下的
Stage 1 工程（`Song.dawproject`、分轨、preview、MIDI、乐谱、分析 JSON、Serum 音色）：

- **项目浏览**：每首歌的 BPM / 调 / 小节 / 四轨音符数 / 主动评估修正数 / 待复核数 / audit 标记，以及 4 条参考
  preview 与混音/分轨播放、MIDI 与 MusicXML/PDF 乐谱下载、`Song.dawproject` 与 `report.md` 下载。
- **待复核队列**：主动评估层输出的 `analysis/review_queue.json`（声部 / 种类 / 小节 / 拍 / 时间 / 音高 / 当前值 /
  候选 / 原因 / 证据 / 优先级），可按声部、类型、优先级筛选，点击一行从对应分轨的时间点试听。
- **分析数据**：浏览 `tempo / drums / bass / vocals / chords / audit / active_adjustments / review_queue` 等 JSON。
- **运行新歌**：输入本地音频/文件夹路径，或直接上传音频；后台以子进程运行 `python -m drumscribe.stage1`
  （与命令行同一套管线：分轨、鼓、贝斯、人声、和弦、主动评估、Serum 音色），进度/日志实时显示，完成后自动出现在列表。
- **Agent / 脚本接口**：`GET /api/stage1/guide` 给出机器可读工作流；`python scripts/stage1_agent.py list|show|review|run|download|jobs`
  是纯标准库客户端（`--server` 或 `DRUMSCRIBE_UI_URL` 指定 viewer 地址）。可用环境变量
  `DRUMSCRIBE_STAGE1_ROOTS`（`;` 分隔的多个工程根目录）与 `DRUMSCRIBE_STAGE1_OUT`（新任务输出目录）调整位置。
  `--read-only` 下只读浏览，提交任务按钮与写接口被禁用。设计和调查见 [docs/stage1-web-platform-plan.md](docs/stage1-web-platform-plan.md)。

### 部署到公网

```bash
uv run python -m drumscribe.ui --login 名:密码 --read-only              # 登录 + 只读
uv run python -m drumscribe.ui --login-file 密码文件 --base-path /band  # 反向代理的子路径下
```

`--login-token`（访问码，或直接打开 `/?key=…` 链接）、`--allow-host`（反向代理 / Tailscale 域名）、
`--stretch-engine finer|faster`（1–2 核的小服务器用快的 R2）。`scripts/export_server.py` 导出轻量服务器副本：
只有 viewer（无 torch、不跑分轨和识别），音频转成 m4a。

## 流水线与节拍网格

BS-RoFormer-SW（audio-separator）分轨 → Beat This! 节拍 / 重拍 → ADTOF（PyTorch 版）5 类击打检测
→ MDX23C-DrumSep 鼓内分离 + 细分（开 / 闭镲、ride / crash、嗵鼓音高）→ 逐拍选细分量化
→ tempo-map MIDI + MusicXML + LilyPond PDF

节拍网格默认 `--grid auto`：以 Beat This! 的速度和正拍相位为起点，用高置信度底鼓 / 军鼓拟合恒定速度，
全曲周期性、击打贴合率和每个 15 秒窗口都通过检查才采用；否则回退到局部平滑的跟踪拍点（`--grid tracked`，
`--grid constant` 强制用恒速候选）。小节线在修复后的拍序上由重拍加权投票决定，默认固定 4/4。
原始 JSON 拍点不变，重新运行已有歌曲会从缓存重新计算网格，无需重跑分轨和检测。
细节见 [docs/tempo-map.md](docs/tempo-map.md)，网格对比见 [docs/grid-benchmark.md](docs/grid-benchmark.md)。

命令行的常用选项：

```bash
uv run drumscribe "song.flac" --separator htdemucs   # 快速模式（Demucs，约 1 分钟，镲片较差）
uv run drumscribe "song.flac" --stem "xxx (ドラム).wav" --tag logic   # 用外部分好的鼓轨
uv run drumscribe "song.flac" --adt-input mix       # 用原曲而不是鼓 stem 做转录（对比用）
```

## 开发

```bash
uv sync --extra dev                                        # mir_eval：评测 / 实验用；只用程序本身就 uv sync
uv run python -m unittest discover -s tests -v
scripts/check.sh                                           # 提交前全部检查：ruff、Python 测试、前端测试
uv run --extra dev python -m drumscribe.dev.benchmark            # 跑 benchmark/songs.json 全部曲目 -> docs/benchmark-report.md
uv run --extra dev python -m drumscribe.dev.evaluate work/<song>/transcription.<tag>.json reference.mid   # 对照手扒 MIDI 打分
uv run --extra dev python -m drumscribe.dev.fine_train train     # 用 benchmark 曲目的手扒谱训练镲片细分模型 -> data/cymbal_clf.joblib
uv run --extra dev python -m drumscribe.dev.fine_train loso      # 留一首验证细分效果
scripts/export_release.py    # 给别人用的干净副本 -> python-export/<日期>/drumscribe
```

## 文档

- [docs/viewer.md](docs/viewer.md) — 界面与操作；[docs/band-room.md](docs/band-room.md) — 乐队房间
- [docs/processing.md](docs/processing.md) — 处理步骤、可选算法、模型下载
- [docs/tempo-map.md](docs/tempo-map.md) — 速度和小节线怎么定；[docs/grid-benchmark.md](docs/grid-benchmark.md) — 网格对比报告
- [docs/architecture.md](docs/architecture.md) — 代码结构；[docs/import-risks.md](docs/import-risks.md) — 导入时会检查什么
- [docs/install-linux.md](docs/install-linux.md) — Linux / WSL2 安装
- [docs/feasibility.md](docs/feasibility.md) — 可行性分析、技术路线；[docs/benchmark-findings.md](docs/benchmark-findings.md) — benchmark 结论归纳；[docs/benchmark-report.md](docs/benchmark-report.md) — 自动生成的逐曲报告
- [docs/audio-to-daw-project.md](docs/audio-to-daw-project.md) — 从音频到多乐器工程：MVSEP 分轨、逐配器转录、音色仿制、Cubase DAWproject 的可行性与实验记录
