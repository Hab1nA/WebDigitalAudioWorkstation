# 在 Linux / WSL2（NVIDIA GPU）上安装（2026-10-24）

drumscribe 一直在 Apple Silicon Mac 上开发和使用。这份文档说明在 Ubuntu 和 Windows 的 WSL2 上怎么装、怎么用上 NVIDIA GPU。

> **验证状态**：本文写于没有 Linux / CUDA 的 Mac 上。Mac 上验证过的：统一的设备选择（`DRUMSCRIBE_DEVICE`）、
> 强制 CPU 时完整流水线的结果、自检命令本身。**CUDA 路径和 Linux 上的安装步骤是按各库的代码和文档推断的，还没在真机上跑过**：
> 第一次在 Linux 上装好后先跑 `python -m drumscribe.doctor --gpu-test`，有问题把输出贴回来。
> 用户的经验：WSL2 + RTX 2070（8 GB）上用 CUDA 跑 BS-RoFormer，显存够用。待验证清单在 [TODO_linux_verify.md](notes/TODO_linux_verify.md)。

## 快速步骤（Ubuntu 24.04 / WSL2 Ubuntu 24.04）

```bash
# 1. 系统依赖
sudo apt update
sudo apt install -y git curl ffmpeg rubberband-cli libsndfile1 lilypond   # lilypond 只用于 PDF，可以不装

# 2. uv（Python 和依赖都由它装，不需要系统的 Python）
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.local/bin/env   # 或重新开一个终端

# 3. 代码（从 Mac 拷，或 git clone）
cd ~ && git clone <仓库> drumscribe && cd drumscribe
uv sync                   # Linux x86_64 上自动装带 CUDA 12.8 的 torch，约 5 GB 下载

# 4. 模型权重（见下文；最省事是从 Mac 拷）
rsync -a <mac>:.cache/audio-separator/ ~/.cache/audio-separator/
rsync -a <mac>:.cache/torch/hub/checkpoints/ ~/.cache/torch/hub/checkpoints/

# 5. 自检，然后启动
.venv/bin/python -m drumscribe.doctor --gpu-test
.venv/bin/python -m drumscribe.ui --library ~/drumscribe-library
```

浏览器打开 http://127.0.0.1:8765 （WSL2 从 Windows 的浏览器打开同一个地址即可）。

## 为什么推荐 Ubuntu 24.04

| 依赖 | 要求 | 22.04 的 apt | 24.04 的 apt |
|---|---|---|---|
| rubberband（变速） | 3.0 以上（用 `-3` R3 引擎） | 2.0 ✗ 变速会失败 | 3.3 ✓ |
| LilyPond（PDF） | 2.24 以上 | 2.22（可能排版出错） | 2.24 ✓ |
| ffmpeg | 任意较新版本 | 4.4 ✓ | 6.1 ✓ |

Debian 12 也可以（rubberband 3.1、LilyPond 2.24）。22.04 上要用变速，得自己编译 Rubber Band 3。

## Python 依赖和 CUDA 版 torch

不需要额外配置：`uv.lock` 里锁的是 PyPI 上的 `torch 2.8.0`，它在 Linux x86_64 上的 wheel **本身就带 CUDA 12.8**
（`nvidia-cublas-cu12`、`nvidia-cudnn-cu12` 等依赖已经在 lock 里，并带有 `sys_platform == 'linux'` 标记）。所以：

- `uv sync` 就能装上能用 GPU 的 torch。不要另外 `pip install torch`，否则会和 lock 里的版本不一致
- 不用装 CUDA Toolkit，只要有 NVIDIA 驱动。CUDA 12.8 的 wheel 建议用 570 以上的驱动（推断：更老的 525 以上通常也能靠兼容模式跑；RTX 50 系列必须用 cu128）
- `audio-separator[cpu]` 保持不变：用到的两个模型（BS-RoFormer-SW、MDX23C DrumSep）都是 PyTorch 模型，跑在 torch 的 CUDA 上，
  不经过 onnxruntime，所以**不需要** `[gpu]` / onnxruntime-gpu
- 不支持：Linux aarch64 上的 GPU（PyPI 的 aarch64 wheel 不带 CUDA）、原生 Windows Python（用 WSL2）

## 用哪个设备

`core/device.py` 统一决定，可以用环境变量覆盖：

```bash
DRUMSCRIBE_DEVICE=auto   # 默认：有 CUDA 用 cuda，否则 Apple 的 mps，否则 cpu
DRUMSCRIBE_DEVICE=cpu    # 强制 CPU（显存不够、驱动有问题时）
DRUMSCRIBE_DEVICE=cpu .venv/bin/python -m drumscribe.ui     # 对服务和它启动的所有处理步骤都生效
```

| 模型 | 步骤 | 加载方式 | Mac（M 系列） | NVIDIA GPU |
|---|---|---|---|---|
| BS-RoFormer-SW | 分轨（默认） | audio-separator，`.ckpt` | mps | cuda |
| HTDemucs 6s / ft | 分轨（备选） | demucs | mps | cuda |
| MDX23C DrumSep | 鼓内分离 | audio-separator，`.ckpt` | mps | cuda |
| Beat This! final0 / final2 | 节拍 | beat_this | cpu | cuda |
| ADTOF | 鼓谱识别 | adtof-pytorch | cpu | cuda |
| 镲片 / 嗵鼓分类 | 细分 | scikit-learn（`data/cymbal_clf.joblib`） | cpu | cpu |

Beat This! 和 ADTOF 本来就只要几秒，在 Mac 上照旧跑在 CPU 上（它们一直如此，没在 MPS 上试过）。
处理面板里显示的预计时间是按 M3 估的，有 GPU 时实际会快一些。

## 模型权重

| 权重 | 位置 | 怎么拿 |
|---|---|---|
| BS-RoFormer-SW、MDX23C DrumSep | `~/.cache/audio-separator/` | 第一次分轨时 audio-separator 自动下载；或从 Mac rsync（约 1 GB） |
| Beat This! final0（默认）/ final2 | `~/.cache/torch/hub/checkpoints/beat_this-final0.ckpt` | **官方服务器（cloud.cp.jku.at）2026-10-22 起返回 503，自动下载会失败**。从 Mac rsync，或从作者在 https://github.com/CPJKU/beat_this/issues/20 给的镜像（f0k.de/pubs/2024_ismir/）下载，保存成上面的文件名 |
| HTDemucs 6s / ft | `~/.cache/huggingface/hub/` | 第一次选用时自动下载 |
| ADTOF | 随 `adtof-pytorch` 包一起装 | — |
| 细分模型 | 项目里的 `data/cymbal_clf.joblib` | 在 git 里，不用另外拷 |

Beat This! 权重的 SHA256（和 Mac 上用的一致，自检会核对）：

```
final0  8c328b45f59d8dd3dff219253ff6a8d6482be57d0133a29140e2febbf8eb8331
final2  8f810c0a44d3a979b0372b00fa61b4e3f83a8f2a6d963c7791b9d4852cdd1abc
```

## 自检

```bash
.venv/bin/python -m drumscribe.doctor            # 只读检查
.venv/bin/python -m drumscribe.doctor --gpu-test # 外加在 GPU 上跑几秒计算
```

逐项列出：系统 / WSL、Python、torch 和它的 CUDA 版本、GPU 型号和显存、torch 是否支持这块卡、驱动版本、每个模型会用哪个设备、
各 Python 包、各模型权重（Beat This! 还核对校验和）、细分模型、ffmpeg / rubberband / lilypond 及版本、曲目库能否写入和剩余空间。
每个问题后面都写了怎么修。有"缺少"项时退出码为 1。

## WSL2 的注意事项

- **GPU 驱动只装在 Windows 那边**（普通的 NVIDIA Game Ready / Studio 驱动），WSL 里不要装 Linux 版的 NVIDIA 驱动，
  也不用装 CUDA Toolkit。WSL 里 `nvidia-smi` 能看到显卡就行；看不到的话，在 Windows 的 PowerShell 里运行 `wsl --update`，然后 `wsl --shutdown`
- **曲目库要放在 Linux 文件系统里**（例如 `--library ~/drumscribe-library`），不要放在 `/mnt/c/...`：跨系统访问很慢，文件锁也不可靠（自检会提醒）
- **从 Windows 的浏览器打开**：WSL2 默认会把 `localhost` 转发到 Windows，直接打开 http://127.0.0.1:8765 即可
- **让局域网里的其他机器访问**（乐队朋友）：
  1. 启动时加 `--host 0.0.0.0`
  2. WSL2 默认的 NAT 网络对局域网不可见。在 Windows 的 `%UserProfile%\.wslconfig` 里写上下面两行，然后 `wsl --shutdown` 重启：
     ```
     [wsl2]
     networkingMode=mirrored
     ```
     （Windows 11 22H2 以上）。也可以用 `netsh interface portproxy` 转发端口
  3. Windows 防火墙放行 8765 端口
- 内存：WSL2 默认最多用 Windows 一半的内存。分轨大约要 4–8 GB；内存小的机器可以在 `.wslconfig` 里调 `memory=`
- 从 Mac 拷曲目库：曲目库可以整个文件夹拷过去用。macOS 的文件名是 NFD 编码，用 `rsync --iconv=utf-8-mac,utf-8` 可以转成 Linux 习惯的 NFC

## 常见问题

| 现象 | 处理 |
|---|---|
| 分轨失败，报 `CUDA out of memory` | 显存不够（6 GB 以下的卡）：改用 HTDemucs 6 轨（处理面板 → 高级），或用 `DRUMSCRIBE_DEVICE=cpu` 启动 |
| 节拍步骤失败，报"模型下载失败（需要联网）" | Beat This! 权重不在本机，官方服务器又是 503：按上面的方法拷过来或下载 |
| 变速报 `rubberband failed` | rubberband 版本低于 3（Ubuntu 22.04）或没装：见上面的版本表，`python -m drumscribe.doctor` 会显示版本 |
| 自检说 torch "没有 CUDA" | 装成了只有 CPU 的 torch：在项目目录重新 `uv sync`，别用 pip |
| 自检说"这个 torch 没有为 sm_xx 编译" | 显卡比 torch 2.8 新（或很老）：把这段输出贴回来；临时用 `DRUMSCRIBE_DEVICE=cpu` |

## 审计记录（2026-10-24，Mac 上读代码得出）

| 项 | 结论 |
|---|---|
| `pyproject.toml` torch `>=2.4,<2.9` | lock 是 2.8.0，Linux x86_64 wheel 带 cu128，不需要 `[tool.uv.sources]` / index 配置；uv.lock 未改动 |
| `beat-this`（GitHub zip）、`adtof-pytorch`（git rev） | 纯 Python 源码包，Linux 上照常构建；装的时候要能访问 GitHub |
| audio-separator 的设备 | 它自己按 cuda > mps > cpu 选，没有参数可以指定；`apply_to_separator` 只在和我们的选择不一致时改它的设备 |
| `core/song.py` `st_birthtime` | 已经有 `getattr` 兜底：Linux 上退回到最早的转录文件时间 / mtime（新导入的歌都有 `song.json` 的 `created`，不受影响） |
| `core/paths.py` `/Volumes` 检查 | 只在路径以 `/Volumes/` 开头时生效，Linux 上不触发 |
| `core/steps.py` `fcntl.flock` | Linux 可用（WSL 下曲目库别放 `/mnt/c`） |
| `parts/drums/importer.py` MuseScore 路径 | 导入 `.mscz` 时用（macOS 默认路径）；Linux 上用 `DRUMSCRIBE_MSCORE` 指定，没有就先在 MuseScore 里导出 MIDI 再导入 |
| ffmpeg | 导入、变速编码要用，audio-separator 启动时也检查；缺失时的提示按平台写 brew / apt |
