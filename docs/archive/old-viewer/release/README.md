# drumscribe

网页版的乐队练习助手：导入一首歌，自动分轨（人声 / 吉他 / 贝斯 / 钢琴 / 鼓 / 其他），在 DAW 式的界面里练习
（静音、独奏某一轨，变速不变调，节拍器，循环）。鼓手还可以自动扒鼓谱，在编辑器里修改，导出 MIDI / MusicXML / PDF。

## 安装

需要 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。

**macOS（Apple Silicon）**

```bash
brew install uv ffmpeg rubberband lilypond     # lilypond 只用于导出 PDF，可以不装
uv sync
```

**Linux / WSL2（NVIDIA GPU）**：见 [docs/install-linux.md](docs/install-linux.md)。

装好后先跑一次环境自检，它会列出缺什么、怎么补：

```bash
.venv/bin/python -m drumscribe.doctor
```

第一次处理歌曲时会自动下载分轨模型（约 1.1 GB，放在 `~/.cache/audio-separator`）。

**节拍模型 Beat This! 要手动下载**：它的官方下载服务器目前不可用（2026-10-22 起），作者在
https://github.com/CPJKU/beat_this/issues/20 里给了镜像。下载 `final0`（默认用的）和 `final2`（处理面板「高级」里的备选，
可以不下），保存成：

```
~/.cache/torch/hub/checkpoints/beat_this-final0.ckpt
~/.cache/torch/hub/checkpoints/beat_this-final2.ckpt
```

下完再跑一次自检，它会核对文件是否完整。

## 使用

```bash
.venv/bin/python -m drumscribe.ui                     # 打开 http://127.0.0.1:8765
.venv/bin/python -m drumscribe.ui --library ~/曲目库    # 曲目放到别的文件夹（会被记住）
.venv/bin/python -m drumscribe.ui --host 0.0.0.0      # 让同一网络里的其他电脑也能打开（只能看，不能改）
```

**乐队一起看谱**：用 `--host 0.0.0.0` 启动，在歌里点工具栏「房间」，乐队成员扫码在手机 / 平板上看自己的声部，
光标跟着你的播放走；每人的谱可以导入 Guitar Pro / MuseScore / MusicXML。见 [docs/band-room.md](docs/band-room.md)。

在网页上「导入」一首歌（mp3 / m4a / flac / wav …）。拍点几十秒就好，可以先练；分轨和鼓谱在后台排队处理，
顶栏的「⚙ 处理」可以看进度。界面的详细说明见 [docs/viewer.md](docs/viewer.md)。

**曲目存在哪里**：默认在 `~/Music/drumscribe`（没有 `~/Music` 时是 `~/drumscribe`），不在程序文件夹里。
所以换成新版本的程序时，直接用新文件夹启动就行，歌曲和编辑都还在。

## 文档

- [docs/viewer.md](docs/viewer.md)：界面和操作
- [docs/processing.md](docs/processing.md)：处理步骤、可选的算法、模型下载
- [docs/tempo-map.md](docs/tempo-map.md)：速度和小节线是怎么定的
- [docs/import-risks.md](docs/import-risks.md)：导入时会检查什么
- [docs/install-linux.md](docs/install-linux.md)：Linux / WSL2 安装
- [docs/architecture.md](docs/architecture.md)：代码结构

文档里提到的 `experiments/`、`docs/misses.md` 之类是开发时的实验记录，没有随这个版本导出。
