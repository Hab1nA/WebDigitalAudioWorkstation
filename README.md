# drum-transcriber

从歌曲中自动扒鼓谱：分轨 → 节拍识别 → 鼓件级事件识别 → MIDI / 鼓谱，配网页端可视化与人工修正。

## 三层结构
1. **核心流水线**：复用分轨模型（Demucs / RoFormer）+ 节拍/重拍跟踪
2. **鼓件识别**（新工作的重心）：kick / snare / hihat / toms / crash / ride 的击打事件检测与分类；利用"同一首歌里的鼓声高度相似"做逐首歌自适应
3. **网页编辑器**：波形 + 鼓格子视图 + 原声/识别结果对比播放 + 手工修正 + 导出

## 用法
```bash
uv sync                      # 依赖；另需 `brew install lilypond` 生成 PDF
uv run drumscribe "song.flac"            # -> work/<song>/ 下的 drums.wav, transcription.*.json, drums.*.mid, score.*.pdf
uv run drumscribe "song.flac" --adt-input mix   # 用原曲而不是鼓 stem 做转录（对比用）
uv run python -m drumscribe.evaluate work/<song>/transcription.stem.json reference.mid   # 对照手扒 MIDI 打分
```

流水线：Demucs(htdemucs) 分轨 → Beat This! 节拍/重拍 → ADTOF(PyTorch 版) 5 类击打检测 → 逐拍选细分量化 → tempo-map MIDI + LilyPond PDF

## 文档
- [docs/feasibility.md](docs/feasibility.md) — 可行性分析、技术路线、风险、路线图

## 状态
- 2026-10-10：立项，完成可行性分析
- 2026-10-10：M1 骨架跑通（两首测试曲出 PDF + MIDI）。已知问题：
  - 只有 5 类（kick/snare/tom/hihat/cymbal），没有开合镲、ride/crash、嗵鼓高低区分
  - 节拍跟踪可能出现速度翻倍（Star-mine 识别为 200 BPM，待确认）；目前固定 4/4，相位由重拍投票
  - 鬼音只按力度阈值加括号，未校准
  - 下一步：从 Logic 导出手扒 MIDI → evaluate 打分；stem vs mix 输入对比
