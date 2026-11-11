# drum-transcriber

从歌曲中自动扒鼓谱：分轨 → 节拍识别 → 鼓件级事件识别 → MIDI / 鼓谱，配网页端可视化与人工修正。

## 三层结构
1. **核心流水线**：复用分轨模型（Demucs / RoFormer）+ 节拍/重拍跟踪
2. **鼓件识别**（新工作的重心）：kick / snare / hihat / toms / crash / ride 的击打事件检测与分类；利用"同一首歌里的鼓声高度相似"做逐首歌自适应
3. **网页编辑器**：波形 + 鼓格子视图 + 原声/识别结果对比播放 + 手工修正 + 导出

## 用法
```bash
uv sync --extra dev          # 依赖（--extra dev：评测 / 实验用的 mir_eval；只用程序本身就 uv sync）；另需 `brew install ffmpeg rubberband lilypond`（lilypond 只用于 PDF）
.venv/bin/python -m drumscribe.doctor                              # 环境自检：GPU、模型权重、外部命令、曲目库
.venv/bin/python -m drumscribe.ui                                  # 网页界面 http://127.0.0.1:8765
.venv/bin/python -m drumscribe.ui --library /Volumes/硬盘/曲目库     # 曲目库放到别处（会被记住；--library default 回到 work/）
uv run drumscribe "song.flac"            # 默认 BS-RoFormer 分轨 -> work/<song>/ 下的 drums.*.wav, transcription.*.json, drums.*.mid, score.*.pdf
uv run drumscribe "song.flac" --separator htdemucs   # 快速模式（~1 分钟，镲片较差）
uv run drumscribe "song.flac" --stem "xxx (ドラム).wav" --tag logic   # 使用外部分好的鼓轨
uv run drumscribe "song.flac" --adt-input mix   # 用原曲而不是鼓 stem 做转录（对比用）
uv run --extra dev python -m drumscribe.dev.evaluate work/<song>/transcription.<tag>.json reference.mid   # 对照手扒 MIDI 打分
uv run --extra dev python -m drumscribe.dev.benchmark    # 跑 benchmark/songs.json 中所有曲目 -> docs/benchmark-report.md
uv run --extra dev python -m drumscribe.dev.fine_train train   # 用 benchmark 曲目的手扒谱训练镲片细分模型 -> data/cymbal_clf.joblib
uv run --extra dev python -m drumscribe.dev.fine_train loso    # 留一首验证细分效果
.venv/bin/python scripts/export_release.py   # 给别人用的干净副本 -> python-export/<日期>/drumscribe（只含最后一次提交；docs/release/ 里的文件放到副本根目录）
```

Linux / WSL2（NVIDIA GPU）上的安装见 [docs/install-linux.md](docs/install-linux.md)。模型默认用 cuda > mps > cpu，`DRUMSCRIBE_DEVICE=cpu` 可强制用 CPU。

流水线：BS-RoFormer-SW（audio-separator）分轨 → Beat This! 节拍/重拍 → ADTOF(PyTorch 版) 5 类击打检测 → MDX23C-DrumSep 鼓内部分离 + 细分（开/闭镲、ride/crash、嗵鼓高/中/低）→ 逐拍选细分量化 → tempo-map MIDI + LilyPond PDF

## 节拍与小节网格

默认 `--grid auto`：以 Beat This! 的速度范围和正拍相位为起点，用高置信度底鼓/军鼓拟合恒定速度。
只有全曲周期性、击打贴合率及各个 15 秒窗口都通过检查时才采用（八分音符网格，或对十六分音符密集的律动用更严格容差的十六分网格）；否则回退到局部平滑的跟踪拍点。
小节线在修复后的拍序上由重拍加权投票决定，默认仍是固定 4/4，不自动识别变拍号。
原始 JSON 拍点不变，重新运行已有歌曲会从缓存重新计算网格，无需重跑分轨和检测。

```bash
uv run drumscribe "song.flac" --grid auto       # 默认：自动选择
uv run drumscribe "song.flac" --grid tracked    # 使用跟踪拍点，适合检查回退结果
uv run drumscribe "song.flac" --grid constant   # 强制使用恒速候选（仍需要足够的击打证据）
uv run python -m drumscribe.dev.grid_benchmark      # 对比两种网格，参考谱只参与评分
uv run python -m unittest discover -s tests -v
```

提交前跑一遍全部检查（ruff、Python 测试、前端测试）：`scripts/check.sh`。

拟合只搜索跟踪速度附近 ±8%，暂不修复整曲半速/倍速判断错误；短曲或底鼓/军鼓证据不足时自动回退。
MIDI 保留音频时间起点；跨越音频起点的弱起拍允许负的网格起点，吸附到负时间的音符在 MIDI 中保留于 0 秒。
验证结果见 [网格对比报告](docs/grid-benchmark.md)。

## 文档
- [docs/viewer.md](docs/viewer.md) — 界面说明；[docs/band-room.md](docs/band-room.md) — 乐队房间（每人手机上跟着看自己的声部）
- [docs/feasibility.md](docs/feasibility.md) — 可行性分析、技术路线、风险、路线图
- [docs/benchmark-findings.md](docs/benchmark-findings.md) — Benchmark 第一轮问题归纳（3 首手扒谱）
- [docs/benchmark-report.md](docs/benchmark-report.md) — 自动生成的逐曲详细分析（`python -m drumscribe.dev.benchmark`）

## 状态
- 2026-10-10：立项，完成可行性分析
- 2026-10-10：M1 骨架跑通（两首测试曲出 PDF + MIDI）。已知问题：
  - 只有 5 类（kick/snare/tom/hihat/cymbal），没有开合镲、ride/crash、嗵鼓高低区分
  - 固定 4/4，相位由重拍投票；Star-mine 200 BPM 已确认正确，但主歌 16 分踩镲偏多，待查
  - 鬼音只按力度阈值加括号，未校准
  - 下一步：从 Logic 导出手扒 MIDI → evaluate 打分；stem vs mix 输入对比
- 2026-10-10：节拍网格做局部线性平滑（Beat This! 输出量化在 20 ms 帧上，导致速度偏到 176，实际 182），网格从 t=0 开始。
  いつだって僕らは 对照手扒谱（MuseScore 导出 MIDI）：

  | | kick | snare | tom | hihat | cymbal |
  |---|---|---|---|---|---|
  | 原始检测 F1（±50 ms） | 0.94 | 0.93 | 0.78 | 0.74 | 0.80 |
  | 量化后 F1（±30 ms） | 0.94 | 0.92 | 0.77 | 0.74 | 0.79 |

  量化几乎无损，误差全在检测/分类：踩镲误报（多在底鼓位置、ride 段落）、嗵鼓漏检（落地嗵/高嗵）、底鼓在军鼓/落地嗵处误报。
- 2026-10-10：分轨来源对比（同一首，ADTOF 原始检测 F1 ±50 ms）：

  | 输入 | kick | snare | tom | hihat | cymbal |
  |---|---|---|---|---|---|
  | Demucs htdemucs 鼓轨 | 0.94 | 0.93 | 0.78 | 0.74 | 0.80 |
  | **Logic Pro 鼓轨** | 0.94 | 0.92 | **0.83** | **0.85** | **0.88** |
  | 原曲 mix | 0.94 | 0.93 | 0.80 | 0.69 | 0.73 |

  - 分轨质量主要影响踩镲/镲片：Demucs 版在 ride 段把 ride 报成 hihat，Logic 版正确报成 cymbal
  - 追加 BS-RoFormer-SW：kick 0.94 / snare 0.92 / tom 0.83 / hihat 0.84 / cymbal 0.87，与 Logic 持平 → 设为默认分轨（M3 上约 4 分钟/首，首次需下载 ~700 MB 权重）
  - 系统性误报：**反拍只有底鼓的位置**常多出 hihat/cymbal（用户确认第 11/13 小节只有正拍开镲、36–43 只有正拍 ride）。
    推测是 ADTOF 的 BiRNN 从音游谱里学到了"底鼓常伴随踩镲"的共现先验。这些误报置信度偏低（中位 ~0.5 vs 真值 ~0.7）
  - 实验：与底鼓重合的 hihat 要求 conf ≥ 0.55 → hihat F1 0.85→0.88（Logic）/ 0.74→0.80（Demucs），cymbal 无益。只在单曲上调过，暂未进默认流程
