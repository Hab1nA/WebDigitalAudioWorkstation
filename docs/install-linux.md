# 在 Linux / WSL2 上安装与运行

本文针对重构后的 drumscribe 统一工作台（`drumscribe.ui` + `drumscribe.transcribe`）。旧的曲目库 / 浏览器拆解台
安装说明已归档到 [archive/old-install-linux.md](archive/old-install-linux.md)，其中 `--library`、8765 端口、
`drumscribe.doctor` 等命令已不存在。

> **验证状态**：当前重构版本主要在 Windows 上开发与验证；以下 Linux 步骤依据 `pyproject.toml` 与依赖库的官方安装方式
> 整理，尚未在全新 Linux 机器上逐条实测。第一次部署时请按「验证清单」逐项确认。

## 系统依赖（Ubuntu 24.04 / WSL2 Ubuntu 24.04）

```bash
sudo apt update
sudo apt install -y git curl ffmpeg libsndfile1
# 可选：预览音频（FluidSynth + 一个 GM SoundFont，如 fluid-soundfont-gm）
sudo apt install -y fluidsynth fluid-soundfont-gm
# 可选：PDF 乐谱
sudo apt install -y musescore3   # 或安装 MuseScore 4，并设置 DRUMSCRIBE_MSCORE 指向 CLI
```

- Python 3.11+ 通过 [uv](https://docs.astral.sh/uv/) 管理，不需要系统 Python 版本完全匹配：

  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  source ~/.local/bin/env
  ```

- MVSEP 分层分轨需要本机 `mvsep_cli` 和有效 token（配置文件放在仓库外，例如 `~/.mvsep_cli_config`；
  不要把 token 写进仓库）。没有 MVSEP 时可以使用已有的 MVSEP 输出目录作为输入（见下文）。
- Serum 2 仅用于在支持的桌面 DAW 中加载 MIDI 轨上的 SFZ；Linux 上不要求 Serum 也能完成扒谱与网页工作台编辑。

## 安装

```bash
git clone <仓库地址> drumscribe
cd drumscribe
uv sync --extra transcribe     # 基础依赖 + SwiftF0/soxr（完整人声/音高扒谱建议）
```

> `uv.lock` 中 Linux x86_64 的 torch wheel 自带 CUDA 运行时；不要额外 `pip install torch` 以免版本错配。
> 仅有 CPU 也能运行，通过 `DRUMSCRIBE_DEVICE=cpu` 强制使用 CPU。

模型权重与外部资源：

| 资源 | 默认位置 / 来源 | 说明 |
|---|---|---|
| audio-separator 模型（BS-RoFormer-SW / MDX23C DrumSep 等） | `~/.cache/audio-separator/` | 第一次分轨时按需下载，或从已有机器复制 |
| Beat This! 权重 | `~/.cache/torch/hub/checkpoints/beat_this-*.ckpt` | 可提前下载/复制；上游下载失败时手动放到此目录 |
| MVSEP CLI 与 token | 本机 `mvsep_cli`、仓库外配置文件 | 用于 MVSEP 输入/分层模式 |
| FluidSynth + SoundFont | 系统安装或 `work/tools/...` 本地路径 | 缺失时预览渲染返回 warning/stale，不阻塞其他产物 |
| MuseScore CLI | `DRUMSCRIBE_MSCORE` 或 PATH | 缺失时 MusicXML 更新但 PDF 标记 stale |

## 启动工作台

```bash
.venv/bin/python -m drumscribe.ui --host 127.0.0.1 --port 8768 --projects ~/drumscribe-projects
```

浏览器打开 <http://127.0.0.1:8768>。`--projects` 可指向任意可写目录（项目会放在其下的子目录中）；
不传时默认使用 `$DRUMSCRIBE_PROJECTS` 或仓库内 `projects/`。样例项目位于 `projects/single_file_test/`。

常用选项：

```bash
# 只读模式：页面禁用写操作，所有 POST/PUT/PATCH/DELETE 返回 403，不修改项目目录
.venv/bin/python -m drumscribe.ui --projects ~/drumscribe-projects --read-only

# 允许局域网访问（注意防火墙与访问控制；默认仅本机）
.venv/bin/python -m drumscribe.ui --host 0.0.0.0 --port 8768 --projects ~/drumscribe-projects
```

在 WSL2 中，Windows 浏览器通常可直接访问 <http://127.0.0.1:8768>。若需要局域网访问，在 Windows 侧放行 8768 端口；
WSL2 NAT 模式下还需端口转发或 `.wslconfig` 的 `networkingMode=mirrored`。

## 直接运行扒谱管线

```bash
# 音频文件、已有 MVSEP 输出目录或曲目目录都可以作为输入
.venv/bin/python -m drumscribe.transcribe /path/to/song.flac --out projects/<id> --title "曲名"
```

产物直接写入 `projects/<id>/`，随后可在网页工作台或 `python -m drumscribe.workbench` 中打开。提交后台任务时，
工作台使用当前 Python 解释器运行 `python -m drumscribe.transcribe`；因此必须用安装了完整依赖的虚拟环境启动
`drumscribe.ui`（例如 `.venv/bin/python`，或 `uv run python`）。

## GPU 与环境变量

- `DRUMSCRIBE_DEVICE=auto`（默认）、`cuda`、`cpu`；在 Linux 上可用 CUDA 时加速分离/转录模型。
- `DRUMSCRIBE_PROJECTS`：默认项目根目录。
- `DRUMSCRIBE_WORKBENCH_URL`：`WorkbenchClient` / CLI 的目标地址（默认 `http://127.0.0.1:8768`）。
- `DRUMSCRIBE_MSCORE`：MuseScore CLI 路径（如 `/usr/bin/musescore` 或 MuseScore 4 AppImage 解包后的可执行文件）。
- `DRUMSCRIBE_READ_ONLY=1`：等价于 `--read-only`。
- `UV_OFFLINE=1`：已有 lock 缓存时离线运行 uv。

## WSL2 注意事项

- **项目目录建议放在 Linux 文件系统**（如 `~/drumscribe-projects`），不要放在 `/mnt/c/...`：跨系统 I/O 很慢，
  大 ZIP（每个项目可上百 MB）与音频缓存会明显拖慢任务和音频解压。
- **GPU 驱动只装在 Windows 侧**（NVIDIA Game Ready / Studio 驱动）；WSL 内不要安装 Linux NVIDIA 驱动。
  `nvidia-smi` 可见显卡后，torch 的 CUDA wheel 即可使用。
- 分轨与模型推理需要较多内存（建议 8 GB 以上可用内存）；显存不足时用 `DRUMSCRIBE_DEVICE=cpu` 或关闭部分声部/细分选项。
- 服务默认写入 `<项目>/.cache/`（音频解包与 peaks）；只读模式会改用系统临时目录。

## 验证清单

在没有 `--read-only` 的情况下逐项检查：

1. `.venv/bin/python -m drumscribe.ui --projects ~/drumscribe-projects` 启动无错误，`GET /api/health` 返回 `ok: true`。
2. 首页能列出样例项目，打开 `projects/single_file_test/`，时间轴/钢琴卷帘播放正常（`python -m drumscribe.workbench` 可辅助确认）。
3. `which ffmpeg`、`which fluidsynth`、`which musescore`（或 `DRUMSCRIBE_MSCORE`）结果符合预期；
   `POST /api/projects/{id}/render` 可按需返回 FluidSynth/MuseScore 的 warning/stale。
4. 用一首短音频运行 `drumscribe.transcribe`，确认输出 `Song.dawproject`、`midi/`、`scores/`、`analysis/`、`audio/`。
5. 项目页的重命名、删除、渲染、上传任务、只读模式（403/禁用）行为与 [workbench.md](workbench.md) 描述一致。

## 常见问题

| 现象 | 处理 |
|---|---|
| 提交任务后日志显示 `ModuleNotFoundError` / 找不到 `drumscribe.transcribe` | 用完整虚拟环境的解释器启动 `drumscribe.ui`（不要用系统 Python 或只含轻量依赖的环境）。 |
| 预览没有更新，warning 提到 FluidSynth unavailable | 安装 `fluidsynth` 与 SoundFont，或配置可用的内置 SoundFont；不影响 MIDI/MusicXML/DAWproject 更新。 |
| PDF 未生成 / stale | 安装 MuseScore CLI 并设置 `DRUMSCRIBE_MSCORE`；MusicXML 仍会更新。 |
| `CUDA out of memory` | 降低 GPU 负载：`DRUMSCRIBE_DEVICE=cpu`，或在「高级设置」关闭 MVSEP DrumSep / GAME 等模型。 |
| 分轨步骤报 Beat This! 权重下载失败 | 手动下载权重放到 `~/.cache/torch/hub/checkpoints/`，或复用已有缓存。 |
| 页面能打开但任务一直失败在分轨 | 检查 MVSEP CLI 是否可运行、token 配置是否就绪，或改用已有的 MVSEP 输出文件夹作为输入。 |
| 浏览器无法打开 8768 | 确认 `--host` 监听地址、WSL 端口转发/Windows 防火墙；默认仅本机时请用 `127.0.0.1` 而不是局域网 IP。 |

旧版安装说明（曲目库、旧 viewer、`drumscribe.doctor`、`--library`）仅作历史参考，位于
[archive/old-install-linux.md](archive/old-install-linux.md)。
