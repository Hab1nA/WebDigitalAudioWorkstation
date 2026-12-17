# 合成器音色的自动复现：调研、物理拆解与实测

> 2026-12-15。目标：给定一首歌，把其中的合成器声部按不同音色准确复现，并自动生成可编辑的 DAW 工程。
> 本文只谈 synth；鼓 / 贝斯 / 钢琴 / 人声见 `docs/audio-to-daw-project.md`。

## 1. 结论

1. **目前没有成熟的端到端方案。** 商用产品最多做到「分轨 + MIDI」，没有一个同时给出「DAW 工程 + 每件乐器 MIDI + 原曲 synth 音色」。开源最接近的是 demixer（stems + MIDI + DAWproject 骨架），但它不写音色，且自称 experimental。
2. **合成器分轨只有一条总轨。** MVSep Synth 输出 `synth` + `other`，模型描述明确把 pad / lead / arp / synth bass / synth percussion 全部并入一条；LALAL.AI 同样。没有工具能把一条 synth stem 再拆成多个重叠音色层。
3. **从音频反推任意 synth 的完整 patch 不可行。** 可复现的研究上限是「已知合成器 + 单音 + 少量参数」：Massive 16 参数 MSE 0.031、Surge XT 165 参数 MSS 6.13；Dexed 的 BiLSTM 只有 25% 测试例「接近匹配」。真实商业 synth（Serum 2）没有公开的 sound-matching 模型。
4. **可行的高保真定义是「参考驱动重合成」。** 本次实现两条腿：
   - **谐波掩码分轨**：每个音符拥有自己的谐波系列；按音色簇做 score-informed 时频掩码。分层保留原始相位与音色，所有层 + 残差 = 原 stem（实测残差 −50.9 dB）。这是准确、完整的那一半。
   - **本曲采样器 / SFZ**：从 stem 的每个音高提取 zone，写成 SFZ multisample。Serum 2 原生支持 `Load SFZ`，可作为可编辑乐器。这是「可编辑」的那一半，但保真度低于音频层。
5. **物理上不可辨识的情况**：两个音色在同一音高 / 同一音区同时发声（unison），谐波完全重合，任何掩码/MIDI 都无法可靠拆开。此时只能合并为一条 `synth stack`，或人工替换其中一层。

## 2. 已有实践（证据）

### 2.1 合成器分离

| 方案 | 输出 | synth 上的已知能力 | 限制 |
|---|---|---|---|
| MVSep Synth (API `render_id=88`) | synth / other | 用户评分 4.62/5（47 票），10,836 次使用；无公开 SDR | 一条总轨；社区反馈会带一点 bass |
| LALAL.AI Synthesizer | synth / rest | 无公开 SDR；社区评价 hit-or-miss | 一条总轨 |
| Moises / SpectraLayers / RX | 无 synth 类别 | synth 进 Keys / Other / 4-stem | 不能拆 |
| Banquet + MoisesDB | 音频 query 分离 | MoisesDB 有 Synth Lead / Synth Pad 细类 | 论文：新增 stem 没有样本超过 5 dB SNR，作者称 unreliable |
| AudioSep / SAM Audio | 文本/音频 query | 无 synth 评测；相似音色重叠被列为困难 | 概念级 query，不能区分同标签 patch |
| score-informed NMF / bespoke | MIDI/score 条件分离 | bespoke 在 A-ha《Take On Me》有 synth-on-synth demo | 无公开代码/指标；同音高仍不可分 |

**结论**：先拿一条 synth stem 是可行的；把它自动拆成 pad/lead/arp 不可行。不同音色只有在**不同音区/不同时间**时才可分。

### 2.2 音色匹配 / 预设检索

| 路线 | 代表 | 实测/上限 | 对本项目的可用性 |
|---|---|---|---|
| 可微分合成器匹配 | Masuda & Saito 2021/2023, DDSP | 参数 L1 0.065–0.177；LSD 3.9–19.6 dB | 需可微分 synth；Serum 不可微 |
| 神经反演 | AST 2024, flow matching 2025, Synth-JEPA | Massive 16 参数 MSE 0.031；Surge XT 165 参数 MSS 6.13 | 只对已知 synth；无 Serum 模型 |
| 进化/GA | Dexed BiLSTM, SpiegeLib | 25% 测试例接近匹配；SpiegeLib 仅 Mac/Linux | Windows 不可用或太慢 |
| 预设检索 | SynthScribe (CLAP), Neural Proxies | 3,528 个 U-he 预设；OpenL3 最佳 | **可行**：Serum 2 有 1406 个工厂 `.SerumPreset`，可离线索引 |
| 音频重合成 | DDSP, WORLD, SMS | 干声下 DDSP 优于 WORLD；混响下打平 | 输出音频，不是 patch；单音强 |
| 自动采样 / SFZ | AutoSimpler, sfizz, DecentSampler | 同音高/力度下近似采样回放 | **最接近「给定 MIDI 重放原音色」** |

**Serum 2 本地事实（2026-12-15 实测）**：
- 工厂库 **1406 个 `.SerumPreset`（2.7 GB）**，不是旧文档写的 626。
- DawDreamer 0.9.0 能加载 Serum 2、枚举 **2622 个宿主参数**，`set_parameter` 对 `Filter 1 Freq`、`Env 1 Attack`、`Main Vol` 等有效；但 `load_preset(.SerumPreset)` 返回 False，`load_vst3_preset` 报 unknown error。**预设想批量渲染需要先经 `serum2-preset-loader` 转成 VST3 state**（该工具只在 Serum 2.1.5 / macOS 验证，本机 2.0.16 未验证）。
- Serum 2 用户手册明确支持 **`Load SFZ`**，不支持 SF2；SFZ 可带 envelope、滤波器、LFO 等。这把「本曲采样器」变成了可直接装进用户 DAW 的东西。
- `serum-render` 可在 Windows 批量渲染 Serum 1/2 预设（778 个约 117–326 秒；`--deterministic` 更慢但消除 warm/cold 差异）。

### 2.3 端到端

| 项目/产品 | 能做什么 | 不能做什么 |
|---|---|---|
| demixer | Demucs + Basic Pitch/MT3 + DAWproject/Reaper/FL 工程 | 不写 instrument/VST/音色；experimental |
| StemForge | 分轨 + MIDI + FluidSynth 预览 + 导出 | 不导出 DAW 工程；GM 音色 |
| RipX DAW | note-level 编辑 + Print Audio to MIDI + 音色替换 | 不导出 DAW 工程；音色人工选 |
| Moises Studio | 27 种 stem + 音频转 MIDI + 600 内置乐器 | 不导出 Cubase/Studio One 工程；音色手选 |
| Ableton / Logic / Cubase | stems + audio-to-MIDI | 明确不保留原音色 |
| DAWproject | 音频 + MIDI + tempo/marker + opaque 插件 state | 无采样器映射语义；Cubase 15 实测 state 不生效 |

## 3. 从物理声学拆解音色

一个合成器音符可以写成：

```
x(t) = Σ_k a_k(t) · sin(2π k f0 t + φ_k(t)) + n(t)
```

- `f0`：音高（可有 glide / vibrato）。
- `a_k(t)`：第 k 次谐波的幅度轨迹。它同时编码了振荡器波形（各次谐波的比例）、滤波器（时变谱包络）和包络（整体衰减）。
- `n(t)`：噪声 / 非谐波分量（detune、FM 边带、失真、 breath）。
- 效果：合唱/Unison（多个微失谐副本）、失真（生成谐波）、延迟/混响（时间扩散）。

**可测量的量**（本次的特征）：24 维音高归一化谐波轮廓、谱质心、谱平坦度、起音时间、衰减斜率、持续电平、音符时长。它们足以区分 pad / lead / arp / bass 这些**音色家族**，也能把同一首歌里的不同 patch 聚成簇。

**不可辨识的量**：
- 同一音高上两层 synth 的谐波完全重合，`a_k(t)` 是两者之和，无法分配。
- 任意 patch 的**离散选择**（wavetable、FM 路由、LFO 目标）不能从和声里唯一恢复；只能检索 + 微调。
- 混响后的干源不可逆；只能把混响留在残差/音频层。

**因此方法不是「猜 patch」，而是**：
1. 测出音符与音色特征；
2. 把每个音符的谐波「所有权」变成时频掩码，分离出各音色的音频层；
3. 用实测的音符/RMS/loop 建本曲采样器；
4. 剩余部分作为残差层，保证完整。

## 4. 本实现

代码：`src/drumscribe/transcribe/synthparts.py`（+ `bp_notes.py`）。

```
synth stem
  ├─ Basic Pitch 复音转谱（bp_notes.py，隔离 .venv-bp）
  ├─ 延长持续音（按前 8 次谐波能量，直到下一个同音高音符）
  ├─ 音色特征 → Agglomerative 聚类（cosine，silhouette 选 K）
  ├─ 谐波掩码分轨
  │    ├─ 每个音符在其 [start, end+tail] 内认领 k·f0 ±30 cents 的 bins
  │    ├─ 多簇共享 bin 按 claim 归一；无人认领的 bin 按该帧各簇谐波能量份额填充
  │    └─ 每簇 ISTFT → 音频层；未建模部分 = 残差
  ├─ 每音高 zone → 采样器（重采样、sustain loop、按音符 RMS 校准、静态谱匹配）
  └─ SFZ multisample（Serum 2 Load SFZ / sfizz / TX16Wx）
```

关键实现细节：
- STFT 分块 24 s、重叠 0.4 s；只写每块的 core，重叠区两个 fade 相加为 1。之前整块写入会把重叠区叠加成 +3 dB，已修正。
- 谐波掩码宽度取 `min(±30 cents, 0.3·f0)`；不设上限时高次谐波的掩码会连成一片，把整个高频都放进来。
- 采样器的 loop 只在持续段能量 ≥35% 时启用；从 `a[:loop_end]` 开始循环，避免在 release 尾部接 loop 产生 click。
- 单簇时掩码恒为 1：分轨输出与输入的相关 0.99995，残差 −39.5 dB。

## 5. 实测

### 5.1 合成双音色（saw 长音 + square 琶音，时间重叠，已知 ground truth）

用已知音符、已知簇做分轨（隔离聚类误差）：

| 层 | SI-SDR | log-mel | 谱形状 | 相关系数 |
|---|---|---|---|---|
| saw | 8.09 dB | 5.59 dB | 2.07 dB | 0.930 |
| square | 10.24 dB | 1.33 dB | 1.34 dB | 0.956 |

分层和 + 残差 vs 原混合：−22.7 dB。说明重叠但不同音高的两层可以被谐波掩码分开；高频共享谐波处有泄漏（saw 的 5.6 dB 主要来自这里）。

### 5.2 单音色恒等检查

一个簇、一个持续音：输出与输入相关 0.99995，残差 −39.5 dB。分块/ISTFT/写回没有引入可听误差。

### 5.3 ライトダンス（サカナクション，212 s）

- MVSEP Synth（`sep_type=88`，注意：`86` 是 Timpani）→ 1 条 synth stem，−24.3 dBFS。
- Basic Pitch：1628 个音符，音高 24–101，中位时值 0.23 s。
- 聚类：2 簇（1616 / 12 音符）——这首歌的 synth 实际上基本是**一个音色**。
- 分层：主层能量 −0.1 dB（≈100%），第二层 −23.0 dB；分层和残差 −50.9 dB（完整重建）。
- 采样器近似：log-mel 11.4 dB、shape 8.6 dB——**不合格**，只作为可编辑占位，默认静音。
- 结论：当 stem 是单一音色时，音频层就是原音色本身；多音色情形由 5.4 的新宝島验证。

### 5.4 新宝島（多音色验证，全曲 304 s）

- Basic Pitch：3531 个音符。
- 聚类（KMeans + silhouette + 最小簇 4%）：2 簇，2636 / 895 音符。
  - **Pad 1**：音区 55–70，谱质心 2680 Hz，attack 0.149 s，能量 −3.9 dB。
  - **Pad 2**：音区 27–45，谱质心 3415 Hz（更亮），attack 0.179 s，能量 −5.9 dB。
- 分层 + 残差：−65.2 dB（几乎完全重建）。
- 采样器近似：log-mel 8.71 dB、shape 7.46 dB（仍只作占位）。
- 90 s 片段交叉验证：2 簇 284 / 823，低音区 31–58 vs 高音区 48–74，能量 −6.7 / −3.4 dB，残差 −48.7 dB。
- 判断：两层沿**音区 + 亮度**分开，能量均衡；这很可能是「低音区 synth（bass/arp）」与「中高音区 pad/lead」两个角色。没有 ground truth，不能断言是两个不同 patch，但作为「不同音色的音轨」已经比单条 synth stem 多出一层可听、可编辑的信息。
- 工程：`work/synth_project/新宝島/Song.dawproject`，158 BPM / 803 beats / 16 轨 / 3531 个 MIDI 音符，
  参考与残差静音，两条 `Synth - Pad 1/2` 音频层可 solo；SFZ 在 `sfz/`。

### 5.5 把音色挂到 MIDI 轨（Serum 2 内嵌 SFZ）

- 旧 `serum_default.vstpreset` 的 Comp/Cont 不是 `XferJson`：上一轮 JUCE base64 解码没有做 bit reversal，
  `61 95 99 ca...` 是误码。Cubase 读到无效 state，只能加载 Serum 默认 patch。
- 用 `serum2-preset-loader` 0.7.0 解 `.SerumPreset`：把 `Oscillator0.MultiSampleOsc0.embedded_sfz`
  换成本曲 SFZ（zone 样本用绝对路径）、`files` 填样本元数据，禁用其余 osc / 滤波器 / mod，
  打开 velocity tracking；写回 `.SerumPreset`，再用 `build_processor_state` / `build_controller_state`
  组成合法 `.vstpreset`（Comp/Cont 都以 `XferJson` 开头）。
- 两个工程的 MIDI 轨 State 已换成 `serum/serum_Pad_*.vstpreset`。DawDreamer 里把 `.vstpreset`
  拆回 `VC2!` 加载，与 `patch.state` 输出相关 1.0。
- **待 Cubase 验证**：导入 `work/serum_custom/probe/Probe.dawproject`（6 个音符、7.7 KB）。若 Serum
  预设名显示 `serum_custom Pad 1` 且音色是样本而不是默认 saw，说明 Cubase 应用了 `<State>`；若仍是
  默认 saw，说明 Cubase 不应用 DAWproject 的 VST3 state，只能在 Serum 里手动 `Load SFZ`。

## 6. 质量等级与边界

| 交付物 | 等级 | 依据 |
|---|---|---|
| 完整 synth 重建（reference + layers + residual） | **A** | 相加 = 原 stem（−50.9 dB 残差） |
| 单音色分层音频 | **A−** | 原始相位/音色；只受同音高重叠影响 |
| 多音色分层音频（不同音区） | **B+** | 合成双音色 SI-SDR 8–10 dB；新宝島两层能量 −3.9 / −5.9 dB（无 ground truth） |
| 可编辑 MIDI（清理后的复音 + 主旋律） | **B−** | 合成基准：单音旋律 note F1 0.82/onset 0.93；复音 note F1 0.19→0.23（测试 0.10→0.40）；详见 `docs/transcription-quality.md` |
| 本曲 SFZ 采样器 | **B− / C+** | zone 按音高采样；跨 zone、loop、mask 边缘有损失 |
| Serum patch（内嵌本曲 SFZ） | **B−（待 Cubase 验证）** | MIDI 轨直接发声；预览与 split layer 仍有差距 |
| Serum patch 反推 | **C+（未实现）** | 需要预设索引 + 参数优化；研究上限见 §2.2 |
| 同音高两层 | **不可分** | 谐波完全重合；只能合并或人工 |

## 7. 下一步（按收益排序）

1. **更多音色层**：新宝島 已能稳定分出 2 层（低音区亮层 + 中高音区暗层）；下一步找一首有 3 个以上明确 synth 角色的歌，目标每层能量 >5%。
2. **预设检索**：用 `serum-render` 索引 1406 个 Serum 2 预设，log-mel + CLAP 召回，top-20 用同一 MIDI 重排；给每层一个「最像的 preset」标签。
3. **更好的转谱**：MuScriptor（权重需 HF 登录）或 Transkun；当前 Basic Pitch 对持续 pad 的 offset 偏短，`extend_held_notes` 只是修补。
4. **SFZ 验收**：在 Cubase 15 里用 Serum 2 `Load SFZ` 打开本曲 SFZ，确认 zone/loop/envelope；备选 sfizz / TX16Wx。
5. **同音高重叠**：不做自动拆分；在 DAW 里合并为 `synth stack`，用分层 MIDI 表达各自的旋律。

## 8. 产物位置与用法

- `work/synthsep/<song>/`：MVSEP synth stem。
- `work/synth_run_full/`：分层、残差、采样器近似、`result.json`。
- `work/synth_project/<song>/`：`Song.dawproject`、`sfz/`、`audio/`、`analysis/`、`report.md`。
- `src/drumscribe/transcribe/synthparts.py`：算法与 SFZ 导出。
- `docs/audio-to-daw-project.md`：整条 audio → DAW 的更大计划（本文是其 synth 章节的深化）。

依赖：`py -m pip install --user serum2-preset-loader`（构建 Serum 内嵌 SFZ 的 `.vstpreset`）。

一键生成（缺 synth stem 时自动跑 MVSEP Synth 88，缺音符时自动跑 Basic Pitch）：

```bash
py work/build_synth_project.py <song>
# 可选：<synth_stem> <notes_json> <out_dir>
```

`work/build_synth_project.py` 会做：MVSEP Synth（1 credit）→ Basic Pitch → tempo map → 聚类 →
谐波掩码分层 → SFZ → DAWproject + report。前提是 `C:\Users\XKZ\Music\output\<song>` 已有
7-stem MVSEP 输出（没有就先跑 `batch_separate.py`）。

用法（Cubase 15）：

1. `File > Import > DAWproject` 打开 `Song.dawproject`；工程从第 5 小节进入，tempo map 已写入。
2. 默认可听的是 7 条 MVSEP stem；`Mix (reference)`、`Synth (reference)`、`Synth (residual)`、
   `Synth (sampler approximation)` 和两条 MIDI 轨是静音的。
3. 想听 synth 复现：solo `Synth - <timbre>` 层，并静音 `Other` / `Piano`（它们仍含原 synth 区域）。
4. 想编辑音色：Serum 2 → OSC A/B/C → Multisample → `Load SFZ`，选 `sfz/<timbre>.sfz`；或把
   `sfz/samples/*.wav` 拖进任何采样器。SFZ 的 zone 按实际音高映射，loop 点在持续段。
5. MIDI 轨是 Basic Pitch 转谱，已挂 **本曲专属的 Serum 2 patch**（内嵌 SFZ multisample，
   `serum/serum_Pad_*.vstpreset`），默认静音；solo/unmute `Synth - <timbre> (MIDI)` 即可听设计的音色。
   若 Cubase 没应用 `<State>`（预设名仍是 Init、音色是默认 saw），就在 Serum 里手动 `Load SFZ` 选
   `sfz/<timbre>.sfz`；同时 `Synth - <timbre>` 音频层是精确的参考。

工程体积较大（ライトダンス 约 362 MB），因为 7 条 stem 和 5 条 synth 音频都打包在 `.dawproject` 里；
如果只想听 synth，可以只解压 `audio/synth_*`。
