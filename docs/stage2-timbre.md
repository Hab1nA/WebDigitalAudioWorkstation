# 阶段 2：音色细分、逐首歌聚类、未知音色

> 2026-10-10 开始。目标：在 ADTOF 的 5 个粗类之上，识别更细的音色（开/闭/半开镲、脚踩、ride 弓身/bell/edge、crash、china、splash、嗵鼓高中低、rimshot/sidestick、clap 等），
> 利用"同一首歌音色一致"做聚类修正，并对没见过的音色给出"它像什么"的判断。

## 思路

```
ADTOF 粗类事件 (kick/snare/tom/hihat/cymbal, 时间)
   │
   ├─ 特征：鼓轨上每个事件的时-频片段（按粗类选窗长：镲片需要更长的衰减）
   │
   ├─ ① 细分类器：在"粗类内"做细分（hihat→closed/half/open/pedal；cymbal→crash/ride/bell/edge…）
   │      训练数据 = Logic 音色库单音（带标签） + 合成的同时击打干扰 + 增强
   │      （后续：用户手扒谱对齐出的真实事件，留一首做验证）
   │
   ├─ ② 逐首歌聚类：同一粗类内按音色聚类，簇内投票平滑分类结果；
   │      嗵鼓高/中/低按簇的音高排序决定（各套鼓调音不同，绝对音高不可靠）
   │
   └─ ③ 未知音色：簇离所有已知音色原型都远 → 标记"新音色"，
          给出最近的已知类 + 描述（衰减长短、明暗、噪声度、是否有音高），由用户在编辑器里命名
```

## 训练数据来源（本机）

| 来源 | 内容 | 标签 |
|---|---|---|
| Logic Drum Kit Designer（20 套原声鼓，`.exs` 映射 + consolidated `.caf`） | 每个音色多力度层、多 round-robin | 区域名称：`HiHat tt o4`、`Ride Bell`、`Snare Rimshot`、`TomHigh` … |
| Logic Electronic Drums（~890 个 `.aif`） | 电子鼓 one-shot | 文件名：`Clap 1`、`Hi-Hat Open`、`Shaker`、`Rim`、`Perc` … |
| 用户手扒谱（3 首）对齐后的检测事件 | 真实分轨后的音色 | GM 音高（细分） |

缺口：本机没有 china / splash 样本 → 先走"未知音色"路径；之后考虑引入公开数据或零样本音频模型（如 CLAP）。

## 评测

沿用 benchmark，新增细分指标（对已匹配上的事件）：
- hihat：closed / open（参考谱 42 / 46），pedal（44）
- cymbal：crash（49/57）/ ride（51/59）/ bell（53）/ china（52）/ splash（55）
- tom：high（48/50）/ mid（45/47）/ floor（41/43）

## 进展记录

- 音色库：解析 Logic Drum Kit Designer 的 `.exs`（`timbre/exs.py`），20 套原声鼓 + ~890 电子 one-shot → 4638 个带细分标签的单音、21 类
  （`python -m drumscribe.timbre.library` → `data/library.npz`）。踩镲开合度 o1–o7 已验证：衰减 0.17 s（闭）→ 0.28 s（半开）→ 0.70 s（开）
  - 缺口：无 china / splash 样本
- 特征：起音后 0–20 / 20–60 / 60–150 ms 三段 log-mel（只看 150 ms：真实歌曲里下一下常在一个八分音符内到来）
- 分类器 v0：音色库 + 合成演奏上下文（同时击打、紧随的下一下、前一下的余音、噪声、EQ 倾斜）训练的逻辑回归
  - 音色库内留出鼓组：21 类准确率 60%（嗵鼓高/中/低跨鼓组本就不可分）
  - **真实歌曲上（3 首，按参考谱细分标签）**：开镲 75%、闭镲 49%、ride 58%、crash 22%、嗵鼓高中低≈随机；军鼓 65% 判成 rimshot（流行摇滚正拍常打边击，参考谱不区分）
  - 结论：干净采样 → 分轨后真实鼓轨的域差距很大
- 逐首歌聚类（KMeans，k=8，同一套特征）纯度：踩镲+镲片 53% / 77% / 60%（いつだって / SUNFADED / 一体）
  - 主要干扰推测为同时击打（踩镲+底鼓 vs 单独踩镲在特征上差异大于 开 vs 闭）
  - 下一步：鼓内部再分离（MDX23C-DrumSep：kick/snare/toms/hh/ride/crash），在子轨上取特征 + 用子轨能量比判断 ride/crash/hh
