# drum-transcriber 进度总结（Recap）

> 截至 2026-10-13。目标：从歌曲自动扒鼓谱 → 打印用鼓谱 PDF（第一优先）、MIDI / Guitar Pro（第二）；
> 配网页界面做 debug 和人工修正。用户是鼓手，主要扒 JPop / JRock。
> 各阶段细节见 `docs/` 下的分文档，本文件是总览。

---

## 1. 现在能做什么

```bash
uv run drumscribe "song.flac"                    # 分轨 → 节拍 → 检测 → 细分 → 量化 → MIDI + PDF
uv run python -m drumscribe.ui                   # 网页界面 http://127.0.0.1:8765
uv run python -m drumscribe.benchmark            # 9 首手扒谱评测 → docs/benchmark-report.md
uv run python -m drumscribe.timbre.fine train    # 用数据集重训镲片细分模型
```

**流水线**（`src/drumscribe/`）

| 步骤 | 实现 | 模块 |
|---|---|---|
| 分轨 | BS-RoFormer-SW（audio-separator），~4 分钟/首；可选 Demucs / 外部鼓轨 | `separate.py` |
| 节拍 / 小节 | Beat This! + 恒速网格拟合（auto / tracked / constant）、重拍投票定小节相位 | `beats.py` `grid.py`* `quantize.py` |
| 击打检测 | ADTOF（PyTorch 移植）5 类：kick / snare / tom / hihat / cymbal | `transcribe.py` |
| 鼓内部分离 | MDX23C-DrumSep：kick / snare / toms / hh / ride / crash，~4 分钟/首 | `substems.py` |
| 细分 | 镲片：子轨能量 + 衰减 → 闭镲 / 开镲 / ride / crash（跨曲模型）；嗵鼓：曲内音高排序 → 高 / 中 / 落地 | `timbre/fine.py` |
| 量化 | 逐拍选细分（16 分 / 三连 / …），最短格 60 ms | `quantize.py` |
| 输出 | tempo-map MIDI；LilyPond 鼓谱 PDF（手 / 脚两声部、开镲 o、ride / crash 记法） | `export.py` |
| 声音样本 | 用户标几个音 → 本曲专用重分类 → 修订版（不改原始结果） | `samples.py` |
| 音色模板 | 本曲样本 → 模板 → NMF 分解 → 激活 / 分离音频 / 存疑与漏报提示 | `templates.py` |

\* `grid.py` / `grid_benchmark.py` / `tests/` 及 `cli.py` `quantize.py` `export.py` `README.md` 中的网格改动**尚未提交**（不是本记录作者的改动，未动过）。

**网页界面**（`ui/`，说明见 `docs/viewer.md`）：共用时间轴，从上到下：小节栏 → 原曲 / 鼓轨 / 子轨波形 → 频谱 →
鼓事件卷帘（叠加参考谱：对 / 类别错 / 多报 / 漏报）→ 音色模板 → 声音样本 → 线性谱面；播放、合成试听（识别结果 / 参考谱）。

---

## 2. 数据集与评测

- `dataset/songs/<id>/`：9 首（原曲 flac + 用户 MuseScore 工程 `score.mscz`），音频不进 git；清单 `benchmark/songs.json`；说明 `dataset/README.md`
- 标注直接用 `.mscz`：MuseScore CLI 导出 MIDI 并缓存（`labels.py`，滚奏合并为一下）
- `mask`：按参考谱小节号排除不可靠段落（Star-mine 第 5–10 小节电子鼓前奏）
- 评测指标：击打 F1（±50 ms）、量化后 F1（±30 ms）、整小节全对率、节奏位置分布、逐小节错误、细分类别混淆（`analyze.py`）

**9 首当前成绩**（BS-RoFormer 鼓轨，ADTOF 粗类 F1 / 整小节全对）

| 曲目 | BPM | kick | snare | tom | hihat | cymbal | 全对小节 |
|---|---|---|---|---|---|---|---|
| いつだって僕らは | 182 | 0.94 | 0.92 | 0.83 | 0.84 | 0.87 | 49/171 |
| SUNFADED | 205 | 0.91 | 0.89 | 0.22 | 0.71 | 0.56 | 40/182 |
| 一体いつから | 175 | 0.92 | 0.73 | 0.43 | 0.65 | 0.46 | 24/185 |
| Star-mine | 197 | 0.98 | 0.97 | 0.61 | 0.78 | 0.75 | 72/181 |
| Butter-Fly | 165 | 0.91 | 0.88 | 0.46 | 0.91 | 0.83 | 62/177 |
| Call your name | 142 | 0.51 | 0.72 | 0.00 | 0.68 | 0.58 | 56/143 |
| ENDROLL | 140 | 0.94 | 0.90 | 0.44 | 0.80 | 0.84 | 29/124 |
| Wherever you are | 87 | 0.94 | 0.82 | 0.83 | 0.37 | 0.61 | 39/104 |
| future | 143 | 0.92 | 0.88 | 0.49 | 0.83 | 0.92 | 23/147 |

镲片细分（9 首留一首验证）：crash 72%、闭镲 70%、开镲 60%、ride 82%。

---

## 3. 实验与结论（按时间）

### 阶段 1：骨架与 benchmark（`docs/benchmark-findings.md`）
- **分轨来源**：BS-RoFormer ≈ Logic Pro ≫ Demucs ≫ 直接用原曲；差异集中在踩镲 / 镲片（hihat 0.74 → 0.84）
- **节拍网格**：Beat This! 输出量化在 20 ms 帧 → 直接取中位数速度偏差（176 vs 182）；部分歌会丢 / 多一拍导致整段小节错位。
  这类 DAW 制作的 JPop 是恒速 → 用鼓点拟合全曲恒速网格，误差 < 7 ms（后被并入网格改动）
- **量化本身几乎无损**（量化前后 F1 一致）；"谱面碎"主要来自网格错位
- **系统性误报**：反拍只有底鼓的位置多出踩镲 / 镲片（推测 ADTOF 从音游谱学到了共现先验）；与底鼓重合的踩镲提高置信度门槛 → +3–6 点
- 一体いつから 多出的"军鼓"不是鬼音：音量 ≥ 正拍军鼓、音色偏暗 → 编曲里另一层声音
- SUNFADED：整体速度稳，但单音时间离散度 25 ms（其他曲 6–10 ms），lo-fi 复古音色

### 阶段 2：音色细分（`docs/stage2-timbre.md`）
- 解析 Logic Drum Kit Designer `.exs` → 4638 个带细分标签的单音（`timbre/library.py`）；纯音色库分类器域差距大（crash 22%、闭镲 49%）
- 曲内无监督聚类纯度只有 53–77%（同时击打 / 力度淹没音色差异）
- **鼓内部分离（drumsep）是镲片细分的最大杠杆**：子轨能量比区分 hh / ride / crash；嗵鼓在 toms 子轨上按曲内音高排序（いつだって 86%）
- **用户手扒谱训练 ≫ 大量干净采样**：留一首验证 crash 68%、闭镲 71%、开镲 79%、ride 78%（3 首时）
- 术语：用户说的"边击" = cross stick（GM 37，轻、木头感）；rim shot 很少用。军鼓不输出 rim shot

### 阶段 3：本曲音色模板（`docs/stage3-exemplars.md`）
- 自动挑"孤立"击打做模板 → 固定模板 NMFD：**kick / snare 有效**（一体いつから 军鼓 P 0.65 → 0.86，可疑声音 60 → 9 个），镲片 / 嗵鼓无效
- 提示校准：「存疑」73–94% 是真多报、「可能漏报」约 80% 是真漏报；「军鼓~嗵鼓 歧义」提示无效已删
- 已做进界面（音色模板层），提示尚未回写到输出

### 阶段 4：本曲专用分类（`docs/stage4-insong-hihat.md`）
- 9 首后开镲跨曲泛化变差（Star-mine 闭镲 6%）：16 分踩镲下 60–150 ms 衰减窗口必混入下一下；该曲踩镲音色本身也特殊
- 逐首标准化 / 两阶段 / "测到下一下之前"的衰减 都救不了
- **关键发现：曲内开 / 闭镲可分 87–96%**（用户的"曲内相对判断"得到证实），跨曲迁移不过去
- 少量本曲标注：开闭镲 71% → 89%（程序挑 ≤20 个 + 通用先验）；推广到 ride/crash（83% → 90%）、嗵鼓（46% → 72%）；
  用户主动挑样本优于当前的自动挑选启发式
- 子轨对曲内分类不加分（鼓轨特征就够）；cross stick 是**检测**问题（17 个只检出 1 个）

### 阶段 5：声音样本工作流（`samples.py`，`docs/viewer.md`）
- 家族：军鼓（军鼓 / cross stick）、嗵鼓（高 / 中 / 落地）、踩镲（闭 / 开 / 脚踩）、镲片（ride / bell / crash / china / splash）
- 方案：标过样本的标签按样本定边界（现有判断作为特征先验），未标的标签保持原判断；踩镲 / 镲片分家族，样本可跨家族移动
  - 失败的方案：把全部现有判断当弱标签一起训练 → 错误先验淹没样本（Star-mine 只到 38%）
- 模拟（每类随机 10 个）：踩镲 + 镲片 73% → 81%，嗵鼓 61% → 81%；**Star-mine 实测 8 个样本：类别错 297 → 94**
- 界面：点击 / 悬停 + 数字键标注，白框 = 样本、白点 = 改判；样本栏连续试听；导出修订版 MIDI / PDF

---

## 4. 主要认识

1. 分轨质量决定踩镲 / 镲片上限；底鼓 / 军鼓已接近可用（多数 0.88–0.98）
2. 对恒速 JPop，"恒速网格 + 小节相位"比逐拍跟踪可靠得多；剩余问题是速度倍半
3. 少量**真实**标注远比大量干净采样有用；**同一首歌内部**的音色区分比跨歌曲规则可靠 → "本曲样本"是主线
4. 子轨的价值在跨曲先验、试听、嗵鼓音高，不在曲内分类
5. 漏检（根本没听到）比分错类更伤，是下一阶段重点

---

## 5. 待改进（除补数据外，按优先级）

| # | 项目 | 证据 | 方向 |
|---|---|---|---|
| 1 | 系统性多报（反拍底鼓处假踩镲） | 一体 397 个踩镲多报中 252 个与底鼓重合 | 把已验证的「存疑」信号 / 置信度门槛用到修订结果 |
| 2 | 速度倍半 | Call your name 71 vs 142 BPM，小节全错 | 网格拟合加 ×2 / ÷2 候选，按击打密度 / 踩镲间隔选 |
| 3 | 漏检 | 每首漏报 139–357；Star-mine 26–31 小节闭镲整段漏；cross stick 17→1 | 第二检测源（子轨起音 / 本曲模板）+ 空白处标样本 |
| 4 | 重复段落一致性 | 整小节全对仅 14–49%；自动谱三连音 1.6–8%（参考谱 0） | 同型小节多数投票、抑制零星三连 / 过碎 |
| 5 | 嗵鼓 | 曲内上限 ~70% | 更稳的音高跟踪 / 每个嗵鼓一个模板 |
| 6 | 输出 | cross stick / 脚踩 / bell / china / splash 借用记法；鬼音未校准；无 GP / MusicXML；无反复 / 段落标记 | 扩展 `export.py`（待网格改动提交后） |
| 7 | 界面编辑 | 只能改类别 | 增删 / 拖动 / 撤销；修订结果回流训练 |
| 8 | 评测方法 | 全局偏移对齐（いつだって 累计漂移 ~40 ms） | 分段对齐；以整小节全对为主指标 |
| 9 | 工程 | 每首 ~10 分钟；测试少；网格改动未合并 | 合并、补测试、可选跳过 drumsep |

建议顺序：1 → 2 → 3 → 4。

---

## 6. 文件索引

| 位置 | 内容 |
|---|---|
| `docs/feasibility.md` | 立项可行性分析 |
| `docs/benchmark-findings.md` / `benchmark-report.md` | benchmark 问题归纳 / 自动生成的逐曲报告 |
| `docs/stage2-timbre.md` | 音色库、子轨、细分分类器、术语 |
| `docs/stage3-exemplars.md` | 本曲模板 + NMFD |
| `docs/stage4-insong-hihat.md` | 本曲专用分类、子轨价值 |
| `docs/viewer.md` | 界面使用说明 |
| `docs/grid-benchmark.md` | 网格对比（未提交的网格改动附带） |
| `experiments/stage2–5/` | 各实验脚本（在仓库根目录用 `.venv/bin/python` 运行） |
| `dataset/`、`benchmark/songs.json` | 数据集与清单 |
| `work/<歌>/` | 每首歌的流水线输出、子轨、样本（`samples.json`）、模板（`templates.json`）、界面缓存 |
| `data/` | 音色库 `library.npz`、镲片模型 `cymbal_clf.joblib` |
