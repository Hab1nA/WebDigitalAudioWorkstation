# TODO：Linux / WSL2 兼容性待验证（2026-10-24）

设备选择、自检命令、安装文档（`docs/install-linux.md`）是在 Mac 上写的。下面这些在 Mac 上没法验证，留待在真机上逐项确认。
每项验证后把结论写回 `docs/install-linux.md`，再从这里划掉。

先在目标机器上跑一次，把输出存下来：

```bash
.venv/bin/python -m drumscribe.doctor --gpu-test
```

## WSL2（RTX 2070 8 GB）

已知（用户的经验）：WSL2 上 CUDA 跑 BS-RoFormer，8 GB 显存够用。

- [ ] `uv sync` 装出的是带 CUDA 的 torch（自检里 torch 显示 "CUDA 12.8 版"），没有手动配 index
- [ ] 自检：GPU 识别成 2070、计算能力 7.5，`--gpu-test` 通过
- [ ] 导入一首歌，完整跑完五个步骤；任务日志里 audio-separator 显示 "setting Torch device to cuda"
- [ ] Beat This!、ADTOF 在 cuda 上的结果和 Mac 上同一首歌一致（拍点、击打数）（拿 Mac 上处理过的同一首歌对比）
- [ ] 每一步的实际耗时（处理面板里的预计时间是按 M3 估的 `rate`，看要不要按设备调整）
- [ ] `DRUMSCRIBE_DEVICE=cpu` 能强制回 CPU
- [ ] Windows 浏览器打开 http://127.0.0.1:8765 能用：播放、变速、导出 PDF
- [ ] 局域网访问：`--host 0.0.0.0` + `.wslconfig` 的 `networkingMode=mirrored`（或 portproxy）+ 防火墙，乐队朋友的机器能打开
- [ ] 曲目库放在 `/mnt/c` 上时自检会给出提醒（只确认提醒，不建议真的这么用）

## 原生 Ubuntu（还没试过）

- [ ] Ubuntu 24.04：按 `docs/install-linux.md` 的 apt 依赖装，自检全部通过
- [ ] NVIDIA 驱动版本要求：文档写的是"建议 570 以上，525 以上通常也行"，这是推断，需要实际确认
- [ ] Ubuntu 22.04：rubberband 2.0 不支持 `-3`，确认自检会报出来、变速失败时的报错带版本提示；
      决定是否值得在 rubberband 低于 3 时自动去掉 `-3`（Mac 上的行为不变）
- [ ] LilyPond 2.22（22.04）排 PDF 是否真会出问题

## 模型权重

- [ ] Beat This! 作者镜像（https://github.com/CPJKU/beat_this/issues/20 ，f0k.de/pubs/2024_ismir/）上的具体文件名，
      下载后的 SHA256 和 `doctor.py` 里的 `BEAT_THIS_SHA256` 是否一致；确认后把下载命令写进安装文档
- [ ] audio-separator 在 Linux 上首次自动下载 BS-RoFormer-SW / MDX23C DrumSep 是否顺利（不从 Mac 拷的情况）
- [ ] HTDemucs 6s / ft 首次自动下载

## 其他

- [ ] 从 Mac 整个拷曲目库过去（文件名 NFD → NFC，`rsync --iconv=utf-8-mac,utf-8`）后，歌曲、编辑记录都能正常打开
- [ ] 显存小于 6 GB 的卡：自检的提醒是否合适，BS-RoFormer 的实际显存占用
- [ ] （可选）Dockerfile：用户说先不做
