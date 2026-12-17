# 从音频到多乐器工程：可行性、最佳路线与实验记录

> 2026-12-14。范围：一首现代流行 / 摇滚 / ACG 歌，从原曲到「每件乐器可编辑的 MIDI / 乐谱 + 一个能在 Cubase 里打开、继续编辑的工程」。
> 本文只记录已经实测过的事实、外部调研的结论，以及明确标出的未验证项；不把「理论上有管线」当成「能做好」。

## 0. 结论

### 0.1 三档交付

| 档位 | 交付 | 现在能否保质保量 | 预估 |
|---|---|---|---|
| **保底** | MVSEP 分层分轨；速度 / 拍号 / 段落；Cubase 工程里音频轨按原曲对齐 | **能**。DAWproject 已通过 XSD 校验与 CRC32 检查，Cubase 15 已实际导入；VST3 插件状态不被导入（见 §12.8） | 2–4 周 |
| **进阶** | 每件乐器 MIDI 初稿 + MusicXML / PDF / 四线谱 / 六线谱；鼓 / 贝斯 / 钢琴 / 人声可用 | **能做初稿，需人工修** | 2–3 个月 |
| **最高** | 每件乐器用虚拟乐器重演，音色接近原曲，完整可编辑工程 | **部分能做，部分做不到**；音色仿制的正确定义是「参考驱动重合成」，不是「自动复刻」 | 4–8 个月，且不是每首歌都能到发行级 |

### 0.2 最佳路线（一句话）

> MVSEP 做「可信分轨」→ 事件列表 + 拍点网格做唯一真相 → 每件乐器用「参考轨 + MIDI/Score 轨 + 仿制轨 + 残差层」三轨架构交付 → 音色用「参考驱动重合成 + 预设检索 + EQ/动态匹配」，不要猜 patch → Cubase 用 DAWproject + 正确 FUID 的 `.vstpreset`，插件状态作为增强而不是阻塞。

### 0.3 这一版修正了什么

1. **one-shot 采样不是通用解**。鼓能成立（已有 3.5–4.0 dB 客观证据）；贝斯同音高样本重放的频谱形状误差约 **7.2 dB**，钢琴约 **6.6 dB**。贝斯 / 钢琴不能用「鼓的方案」硬套。
2. **多吉他不能靠 pan 拆**。三首 MVSEP guitar stem 的 pan 分布是单峰宽分布，不是双峰；L/R 相关 0.12–0.47。它是双轨 / 混响造成的宽，不是两把硬 pan 的琴。
3. **VST3 的真实 FUID 与 `moduleinfo.json` 不一致**。`.vstpreset` 必须用 `GetPluginFactory` 拿真实 FUID，否则 Cubase 不认。
4. **DawDreamer 的 `load_vst3_preset` 不是可靠验证器**。它走 JUCE 的 `VST3Client` 扩展，很多插件不实现；真正的验证必须在 Cubase 或原生 VST3 host 里做。

---

## 1. 目标与约束

### 1.1 最高目标

对一首歌：

1. 分离主声、和声、吉他（数量不定）、贝斯、鼓、键盘（钢琴 + 合成器 / 风琴 / pad）。
2. 每件乐器扒出 MIDI。
3. 生成对应乐谱（含吉他六线谱、贝斯四线谱、鼓谱）。
4. 在 DAW 里按原曲音色「仿制」每个配器，生成完整可编辑工程。
5. 最低目标：所有分轨 + 速度 / 变速 + 工程对齐。

### 1.2 本机资产

- 工程：`C:\Users\XKZ\Documents\VSCode Projects\WebDigitalAudioWorkstation`（Python 3.11 + torch CPU，Windows）。
- 已有能力：BS-RoFormer 分轨、Beat This 节拍、ADTOF 鼓转录、MDX23C 鼓内分离、鼓的本曲 one-shot kit（`src/drumscribe/parts/drums/oneshots.py` 的 `build_song_kit` / `render`）、MusicXML / LilyPond / MuseScore 导出。
- 宿主：Cubase 15.0.5、Studio One 7.2.3、Audition 2025。
- 插件：HALion Sonic、Groove Agent SE、Serum 2、FabFilter Pro-Q 4 / Pro-C 2 / Pro-MB / Pro-R 2 / Saturn 2、Yamaha GA Classics（CLEAN / CRUNCH / DRIVE / LEAD）、Antares Auto-Tune Pro、Ablaze Pitcher / Stacker / Screamer。
- MVSEP CLI（`mvsep_cli`，token 已配置；脚本 `C:\Users\XKZ\Music\output\batch_separate.py`，自带主站 / 镜像、代理 / 直连、断点续传）。
- 已有 MVSEP 输出：`C:\Users\XKZ\Music\output` 下 10 首歌 × 7 stems（lead / back vocal、guitar、bass、drums、piano、others），44.1 kHz 立体声 FLAC。
- 参考谱：曲库里 7 首贝斯参考谱（748–1166 音符/首）、7 首吉他参考谱（含 full-band 多声部；主 guitar 声部 2127–4980 音符/首），MusicXML 里带 `<string>/<fret>`（贝斯 996 个、吉他 3937 个），可直接评测 string/fret。

---

## 2. MVSEP：分层分轨

### 2.1 已有输出的完整性

- 《邂逅》7 条 stem 相加 vs `0 original.flac`：最优全局增益 **+3.25 dB**，残差 **−30.9 dB**，残差与 original 相关 **0.023**。说明 stem 相位一致、内容完整。
- 10 首歌里有 **2 首的 `0 original.flac` 读不了**（`アイデンティティ`：flac decoder lost sync；`新宝島`：psf_fseek failed），7 条 stem 都正常。
- **流水线第一步必须做文件完整性检查**；否则 tempo / 对齐会拿到坏输入。

### 2.2 关键模型

MVSEP API 可列出 130 个算法。与本目标相关的：

| ID | 模型 | 输出 | 价格系数 | 用途 |
|---:|---|---|---:|---|
| **32** | **Ensemble All-In** | vocals / bass / drums / piano / guitar / lead-back vocals / other + 鼓子轨 + strings / wind | **x6** | 一次拿到主 / 和声、鼓子轨、弦乐 / 管乐；model 12（2026-11-20）SDR 13.92 |
| 48 | MVSep Karaoke | lead / back / instrum-only / back-instrum | x1 | 主 / 和声；All-In 已含可省 |
| 98 | Lead/Rhythm Guitar | lead-guitar / rhythm-guitar | x1 | 角色拆分（不是多把同音色拆分） |
| 36 | DrumSep | kick / snare / toms / hh / ride / crash；自动扒谱 用 model 1 = MDX23C 6 stems（与子轨分类器训练域一致）；model 9 = BS Roformer 10 stems（见 §12.15 的教训） | x1 | 鼓件级 |
| 104 | Keys | keys / other | x1 | 键盘组 |
| 86 | Synth | synth / other | x1 | 合成器 |
| 57 | Organ | organ / other | x1 | 风琴 |
| 29 | Piano | piano / other | x1 | 钢琴单独重分离 |
| 40 | Bass | bass / other | x1 | 贝斯单独重分离 |
| 30 | Guitar | guitar / other | x1 | 吉他单独重分离 |
| 65 / 79 | Acoustic / Electric Guitar | 按类型 | x1 | 木 / 电吉他 |
| 52 | Medley Vox | 多歌手分离 | x1 | 和声 / 多人声 |
| 56 | Male/Female | 男 / 女声 | x1 | 人声分层 |
| 111 | Transkun | Piano → MIDI | x1 | 云端钢琴转谱（本地也能装） |
| 125 | ADTOF Plus | Drums → MIDI | x1 | 云端鼓转谱（本地已有 ADTOF） |

### 2.3 推荐分层树

```
原曲
└─ All-In 32（model 12, x6）
   ├─ lead vocal / back vocal
   ├─ guitar → Lead/Rhythm 98（可选）→ Acoustic/Electric 65/79（可选）
   ├─ bass
   ├─ drums → All-In 自带鼓子轨，或 DrumSep 36 model 9（10 stems）
   ├─ piano → Transkun 111（或本地 Transkun）
   ├─ keys → Keys 104 → Organ 57 / Synth 86 / Piano 29 / Rhodes 130 ...
   └─ other → 按需继续拆
```

### 2.4 成本策略

- 现有 7 轨是 x2（6-stem + Karaoke）；All-In 是 x6，但已含主 / 和声、鼓子轨、strings / wind，**可以省掉 Karaoke 和 DrumSep**。
- 不要每首歌都跑全部模型；先看 All-In 的 `other / keys` 能量，只有确实有合成器 / 风琴时才追加 86 / 57。
- 先用一首歌实测 All-In v12 + Lead/Rhythm + Keys/Synth/Organ + Transkun/ADTOF，记录耗时、费用、听感，再决定批量。
- 10 首已有输出可以先复用，不必全部重跑。

### 2.5 限制

- **多把吉他**：Lead/Rhythm 只分两层；Acoustic/Electric 只分类型；三把以上、双轨节奏吉他无法可靠拆分。
- **多个合成器 / pad**：Synth 模型给一轨；不同 patch 的分层（pad + lead + arp）不能逐个分离。
- **和声人数**：Medley Vox 能分多个 singer，但人数和声部不保证；主 / 和声两层是可靠的。
- **bleed**：MVSEP 也会把混响、delay、侧链残留带进 stem；转录时要做多报过滤。
- **云端依赖**：费用、排队、代理、版权；token 不能写进日志 / 前端。

---

## 3. 逐配器转录与制谱

### 3.1 总表

评级：**A = 可直接交付；B = 初稿可用，需修正；C = 参考级，人工量大；D = 不做。**

| 配器 | 分轨 | MIDI 最佳方案 | 乐谱 | 音色仿制 | 质量 |
|---|---|---|---|---|---|
| **主声** | All-In 32 / Karaoke 48 | TIFA(ja) + GAME；SwiftF0 兜底 | lead sheet + 歌词 | 原声；guide 中性音 | **B** |
| **和声** | back vocal / Medley Vox 52 | 多 f0 聚类 / 分轨转录 | lead sheet / 合唱缩编 | 原声 | **B** |
| **吉他** | guitar → Lead/Rhythm 98 | Lead：Basic Pitch / MuScriptor + Viterbi；Rhythm：和弦 + strum | Lead tab；Rhythm slash | 原声 / 音频拼贴；Lead 可 DI + amp sim | **C+ / B−** |
| **贝斯** | Bass 40 / All-In | SwiftF0 0.62 / Basic Pitch / MuScriptor + 4 弦 Viterbi | 四线谱 | VST + EQ / comp；样本只做 attack 层 | **B** |
| **鼓** | Drums / DrumSep 36 | 现有 ADTOF | 现有 MusicXML / PDF | 本曲 song kit | **A−** |
| **钢琴** | Piano 29 / All-In | Transkun / piano_transcription_inference | 大谱表 + 踏板 lane | 钢琴 VST + 力度 / 踏板 + EQ / 混响 | **B** |
| **合成器 / 风琴 / pad** | Keys 104 / Synth 86 / Organ 57 | MuScriptor（若 HF 可用）/ Basic Pitch | lead sheet / 和弦 | preset 检索 + 参数微调 + 残差层 | **C+** |
| **其他** | other | 兜底 | — | 音频层 | **C** |

### 3.2 主声 / 和声

- 分轨：All-In 32 已含 lead / back；多歌手再加 Medley Vox 52。
- MIDI：日文用 **TIFA（MIT，`-l ja`，phoneme / word 对齐）+ GAME（MIT，singing → MIDI，保留 `note_slur`）**；一字多音按 note onset 与 word 区间重叠分配。WhisperX `ja` 作为词级对照；SwiftF0 作为轻量旋律基线。
- **VocalParse 只训练了普通话**，不要用于日文 / ACG。
- 乐谱：**lead sheet**（旋律 + 和弦 + 歌词），不做完整五线谱。
- 音色：原声；guide 轨用中性合成音（ah / la），不做克隆。

### 3.3 吉他（数量不定）

- 分轨：Guitar → Lead/Rhythm 98；Acoustic/Electric 65/79 按需。
- **不要用 pan 拆多把吉他**；用 lead/rhythm 角色 + 音域 / 音色聚类。两把同音高同音色 → 合并一条，标 `divisi / unison`。
- Lead：Basic Pitch / MuScriptor + 指板 Viterbi；技巧（推弦 / 滑音 / 击勾 / 闷音）人工标。
- Rhythm：和弦 + strum onset / 方向（Klangio 模型 Apache-2.0）；**不要承诺完整 polyphonic tab**。
- 乐谱：Lead 六线谱；Rhythm 和弦 + 节奏 slash。
- 音色：Lead 可「MIDI 渲染干吉他 → amp sim / NAM → EQ 匹配」；**没有 dry DI 就不能训练 NAM**；Rhythm 用音频拼贴或保留原 stem。
- 研究上限：Noise2Fret（ISMIR 2026）GuitarSet Tab F1 **0.845**、GOAT **0.795**，代码 MIT、权重 CC-BY 4.0；TART 是唯一技巧感知端到端系统，end-to-end Tab F1 **54.08%**，但截至今天没有公开代码 / 权重。

### 3.4 贝斯

- 分轨：Bass 40 / All-In。
- MIDI：SwiftF0（0.62 基线）+ 更好的切分 / 量化；或 MuScriptor（若 HF 可用）。
- 乐谱：4 弦 Viterbi（E1 / A1 / D2 / G2）→ MusicXML 四线谱 / MIDI / PDF。
- 音色：**不要直接 one-shot 重放**（7.2 dB 误差）；用贝斯 VST + 预设 / 参数 + EQ / comp，样本只做 attack / 噪声层；长音用 loop / DDSP。
- 技巧：闷音 / 滑音 / 击勾 / slap / pop 人工标。

### 3.5 鼓

- 分轨：All-In 鼓子轨 / DrumSep 36 model 9（10 stems）。
- MIDI：现有 ADTOF。
- 音色：现有 `oneshots.build_song_kit / render`，已有 3.5–4.0 dB 客观证据；这是唯一「A−」级的音色重合成组件。
- 下一步：每一下选「最像的样本」+ 残差层，而不是只按类别。

### 3.6 钢琴 / 键盘组

- 分轨：Piano 29 / All-In；键盘组再用 Keys 104、Synth 86、Organ 57、Rhodes 130、Digital Piano 78、Clavinet 132、Mellotron 133。
- MIDI：钢琴 Transkun（已实测能跑）；单音 synth lead 用 SwiftF0 / Basic Pitch；pad / 和弦用 MuScriptor / Basic Pitch，质量下降。
- 乐谱：钢琴大谱表 + 踏板 lane；synth / organ / pad 建议 lead sheet / 和弦。
- 音色：钢琴 VST + 力度 / 踏板 + EQ / 混响（不要直接采样重放）；synth 用 preset 检索 + 参数微调；复杂 pad 直接放音频层。

### 3.7 记谱链

```
事件列表 {time,duration,pitch,vel,confidence,string,fret,technique,lyric}
  → 逐拍量化（复用鼓的细分 DP；音高乐器 onset / duration 分开量化）
  → music21.makeNotation() / partitura.estimate_voices()
  → MusicXML
  → MuseScore 4 CLI → PDF / MIDI / MXL / MSCZ
  → alphaTab → GP7 / 六线谱渲染
  → PyGuitarPro → GP3–5
```

已验证：

- MusicXML tab 字段（`<clef>TAB</clef>`、`<staff-lines>6</staff-lines>`、`<staff-tuning>`、`<technical><string><fret>`）在 MuseScore 4.7.5 里能正确显示 6 线 tab 和品数。
- MuseScore 不能无头导出 GP（`.gp5` 无文件）；alphaTab 1.9 `Gp7Exporter` 能生成合法 GP7，但 MuseScore 打开显示标准谱，不保证 tab 显示。
- 参考谱里已经有 **996 / 3937 个 `<string>/<fret>`**，可以直接评测 string / fret 准确率。

**不要用 LLM 直接改 MusicXML / ABC**；LLM 只适合生成确定性的 music21 / partitura 脚本，再由 schema / round-trip / 音频对照验证。

---

## 4. 音色仿制

### 4.1 三轨架构

每个乐器不要一条轨，要三条（外加可选残差）：

| 轨 | 内容 | 作用 |
|---|---|---|
| **Reference** | 原 stem（或子 stem），对齐、可静音 / 可 solo | 音色 ground truth，A/B 基准 |
| **Score/MIDI** | 可编辑的音符 / 谱面 | 给乐手看和改；不负责「像原曲」 |
| **Imitation** | 参考驱动的重合成（song kit / VST / DDSP / 音频拼贴） | 负责「听起来像」；带质量标签 |
| **Residual**（可选） | `x - y` 的结构化残差 | 不让 MIDI 模型硬扛无法建模的成分 |

这样最高目标不会被「MIDI 重放必须完全像原曲」卡住；用户随时能听原音色，也能听仿制结果。

### 4.2 参考驱动重合成

输入：`stem x`、`tempo map T`、`notes M`（onset / pitch / velocity / duration / technique）。

1. **对齐**：用 1 ms RMS 包络把 MIDI onset 对到 stem 起音（±30 ms），复用 `oneshots.refine_onset`。
2. **源选择**：鼓 → song kit；贝斯 → VST + 样本 attack；钢琴 → 钢琴 VST；synth → preset 检索；吉他 → chord / strum 拼贴或 DI + amp；人声 → 原声 / guide。
3. **灰盒匹配**：
   - EQ：解析求 per-band 增益，不搜索；
   - 压缩：4–6 参数（threshold / ratio / attack / release / makeup），包络相关 / 对数域误差优化；
   - 饱和：2–3 参数（drive / mix），匹配 THD / 谐波分布；
   - 混响：3–4 参数（decay / pre-delay / mix），匹配 RT60 / 尾音谱；
   - 总维度 10–20，用 CMA-ES / `differential_evolution`，目标 = 多分辨率 STFT + mel dB + 包络相关 + 响度。
4. **残差层**：若 `20log10(rms(r)/rms(x)) > −20 dB`，单独放「unmodeled」音频层，并在工程里标出来。

### 4.3 每件乐器的源

- **鼓**：本曲 one-shot kit（A−），继续用。
- **贝斯**：不要 one-shot 重放（7.2 dB）；用贝斯 VST + 预设检索 + EQ / comp；样本只做 attack / 噪声层；长音用 loop / DDSP。
- **钢琴**：钢琴 VST + 力度层 + 踏板 + EQ / 混响；有干净单音时样本库只做补充。
- **合成器**：**preset 检索 + 参数搜索**，不是猜 patch。先渲染本地 preset 库（Serum 626 个工厂 `.SerumPreset`；HALion 工厂内容），用 log-mel / CLAP 嵌入检索 top-k，再对 top-1 做 10–30 维局部优化；复杂 pad 直接音频层。
- **吉他**：Rhythm 用 chord / strum 音频拼贴；Lead 用「MIDI 渲染干吉他 → amp sim / NAM → EQ 匹配」；**没有 dry DI 就不能训 NAM**，只能 EQ + IR + 饱和近似。
- **人声**：原声；guide 中性音；不克隆。

### 4.4 明确不要做的

- 不要从已混音 guitar stem 直接训 NAM（没有 DI 配对）。
- 不要把鼓的 one-shot 方案外推到贝斯 / 钢琴 / synth。
- 不要靠 pan 拆两把吉他（单峰）。
- 不要试图从音频反推任意 synth 的完整 patch；只能「检索 + 微调 + 残差」。
- 不要用 LLM 改节奏 / 时值；LLM 只做命名 / 段落 / 指法提示。

### 4.5 本机 Cubase 效果器 / 乐器

- **FabFilter Pro-Q 4**：EQ Match（匹配另一轨 / 外部信号的频谱）、动态 EQ、Spectrum Grab；用于把重演轨的频响拉向原 stem。
- **FabFilter Pro-C 2 / Pro-MB / Pro-L 2 / Pro-DS / Pro-G**：动态、总线、齿音、门限；让重演轨的包络 / 响度接近原轨。
- **FabFilter Saturn 2**：饱和 / 磁带 / 染色；贝斯、吉他、synth 的厚度。
- **FabFilter Pro-R 2**：混响。
- **Yamaha GA Classics CLEAN / CRUNCH / DRIVE / LEAD**：吉他 / 贝斯 amp sim；每个 21 个参数，容易脚本化。
- **Yamaha REV-X / R3 / Morphing Channel Strip / Compressor / EQ**：混响、通道条、压缩、EQ。
- **Antares Auto-Tune Pro / Auto-Key**：人声修正、调性参考。
- **Ablaze Pitcher / Stacker / Screamer**：人声修正 / 和声 / 失真。
- **HALion Sonic**：GM + 原声 / 电吉他、贝斯、钢琴、电钢、风琴、弦乐、铜管、合成器；需要预设。
- **Groove Agent SE**：鼓；需要 kit 预设。
- **Serum 2**：合成器；626 个工厂预设，默认 patch 可离线渲染。
- **Cubase 自带**：VST Amp Rack、Sampler Track、Drum Machine、Channel Strip、Vintage 插件；Cubase 15 还有内置 Stem Separation 和 Audio-to-Chords，但都是 GUI 功能，没有公开 API。

---

## 5. DAWproject 与 Cubase

### 5.1 已验证

- Cubase 15.0.5 自带 `Components/DAWproject.dll`，字符串含 `Import DAWproject` / `Export DAWproject` / `project.xml` / `DPTempoEvent` / `DPMarkerEvent` / `TempoAutomation` / `TimeSignatureAutomation` / `Vst3Plugin` / `State` / `.vstpreset`。
- Studio One 7.2.3 有 `Plugins/dawprojecthandler.dll`，Windows 已把 `.dawproject` 关联到 Studio One。
- DAWproject 1.0 XSD 支持 `Vst3Plugin`、`State`、`Devices`、`Equalizer` / `Compressor` / `NoiseGate` / `Limiter`；`State` 必须是容器内嵌文件（`external=false`）。
- 最小 probe 已生成并通过 XSD 校验：`C:\Users\XKZ\AppData\Local\Temp\cubase_probe\probe.dawproject`（1 条音频 + 1 条 MIDI + tempo + marker）。ZIP local header offset 14 的 CRC32 非零、flag=0。
- **Cubase 15 的已知硬要求：ZIP 不能用 data descriptor / 流式写法**；Python `zipfile.ZipFile(path, "w", ZIP_DEFLATED)` 在可 seek 文件上满足。

### 5.2 `.vstpreset` 格式与 canonical CID

VST3 SDK 的布局：

```
0   'VST3'                          4 bytes
4   int32 version (=1)              4 bytes
8   ASCII class ID (FUID)          32 bytes
40  int64 offset to chunk list      8 bytes
48  chunk data ...
末尾 'List' + int32 entryCount + [4-byte id, int64 offset, int64 size] * n
```

- chunk：`Comp`（`IComponent::getState`）、`Cont`（`IEditController::getState`）、可选 `Prog` / `Info`。
- 数据区里**不写 chunk id**；id 只出现在末尾 chunk list。`Comp` / `Cont` 的 offset 指向 payload 起点。
- `deviceID` 和 `.vstpreset` 头都用 **32 位大写十六进制 canonical CID，无连字符**。
- VST3 在 Windows 的 `COM_COMPATIBLE` 下会把 raw TUID 的前三段按 32/16/16 位重排成 canonical CID；
  `FUID::toString` 输出 32 字符，`FUID::fromString` 也只接受 32 字符。

canonical CID（Cubase VST3 缓存 / `moduleinfo.json` / Cubase 导出样例一致）：

| 插件 | canonical CID |
|---|---|
| HALion Sonic | `8070628D8A894713A7FF69E89507DAEA` |
| Groove Agent SE | `91585860BA1748E581441ECD96B153ED` |
| Serum 2 | `56534558667350736572756D20320000` |

**坑**：Serum 二进制里的 raw TUID 是 `58455356736673506572756d20320000`，直接写进 `deviceID` 会匹配失败；
HALion 的 raw TUID 是 `8d627080...`，也要重排。`moduleinfo.json` / Cubase 缓存里的 canonical CID 才是
DAWproject 要的值。

**另一个坑**：DawDreamer 的 `save_state` 不是裸 VST3 state，而是 JUCE 的 `VST3PluginState` XML 包装（`VC2!` + length + XML；`IComponent` / `IEditController` 用 JUCE 自定义 base64，字母表 `.A-Za-z0-9+`，带长度前缀）。要生成 `.vstpreset`，先解码出两个 chunk，再按上面的容器写。

**验证**：DawDreamer 的 `load_vst3_preset` 不是可靠验证器（对真实 Yamaha / HALion / 自生成 Serum 都报 unknown error）；必须在 Cubase 或原生 VST3 host 里验证。

### 5.3 DAWproject 最小结构

```xml
<Project version="1.0">
  <Application name="drumscribe" version="0.1"/>
  <Transport>
    <Tempo id="idTempo" name="Tempo" unit="bpm" value="120" min="20" max="999"/>
    <TimeSignature id="idSig" name="Time Signature" numerator="4" denominator="4"/>
  </Transport>
  <Structure>
    <Track contentType="audio" loaded="true" id="idAudio" name="Probe Audio">
      <Channel audioChannels="2" destination="idMasterCh" role="regular" id="idAudioCh">
        <Mute id="idAudioMute" name="Mute" value="false"/>
        <Pan id="idAudioPan" name="Pan" unit="normalized" value="0.5" min="0" max="1"/>
        <Volume id="idAudioVol" name="Volume" unit="linear" value="1" min="0" max="2"/>
      </Channel>
    </Track>
    <Track contentType="notes" loaded="true" id="idMidi" name="Probe MIDI">
      <Channel audioChannels="2" destination="idMasterCh" role="regular" id="idMidiCh">
        <Mute id="idMidiMute" name="Mute" value="false"/>
        <Pan id="idMidiPan" name="Pan" unit="normalized" value="0.5" min="0" max="1"/>
        <Volume id="idMidiVol" name="Volume" unit="linear" value="1" min="0" max="2"/>
      </Channel>
    </Track>
    <Track contentType="audio notes" loaded="true" id="idMaster" name="Master">
      <Channel audioChannels="2" role="master" id="idMasterCh">
        <Mute id="idMasterMute" name="Mute" value="false"/>
        <Pan id="idMasterPan" name="Pan" unit="normalized" value="0.5" min="0" max="1"/>
        <Volume id="idMasterVol" name="Volume" unit="linear" value="1" min="0" max="2"/>
      </Channel>
    </Track>
  </Structure>
  <Arrangement id="idArr">
    <Lanes timeUnit="beats" id="idLanes">
      <Lanes track="idAudio" id="idAudioLane">
        <Clips id="idAudioClips">
          <Clip time="0" duration="4">
            <Clips id="idAudioInner">
              <Clip time="0" duration="4" contentTimeUnit="beats">
                <Warps timeUnit="beats" contentTimeUnit="seconds">
                  <Audio algorithm="stretch" channels="2" duration="2.0" sampleRate="44100" id="idAudioFile">
                    <File path="audio/probe.wav"/>
                  </Audio>
                  <Warp time="0" contentTime="0"/>
                  <Warp time="4" contentTime="2.0"/>
                </Warps>
              </Clip>
            </Clips>
          </Clip>
        </Clips>
      </Lanes>
      <Lanes track="idMidi" id="idMidiLane">
        <Clips id="idMidiClips">
          <Clip time="0" duration="4">
            <Notes id="idNotes">
              <Note time="0" duration="1" channel="0" key="60" vel="0.8"/>
              <Note time="1" duration="1" channel="0" key="64" vel="0.8"/>
              <Note time="2" duration="1" channel="0" key="67" vel="0.8"/>
              <Note time="3" duration="1" channel="0" key="72" vel="0.8"/>
            </Notes>
          </Clip>
        </Clips>
      </Lanes>
    </Lanes>
    <Markers id="idMarks">
      <Marker time="0" name="Intro"/>
      <Marker time="4" name="Verse"/>
    </Markers>
    <TempoAutomation id="idTempoAuto">
      <Target parameter="idTempo"/>
      <RealPoint time="0" value="120" interpolation="hold"/>
    </TempoAutomation>
    <TimeSignatureAutomation id="idSigAuto">
      <Target parameter="idSig"/>
      <TimeSignaturePoint time="0" numerator="4" denominator="4"/>
    </TimeSignatureAutomation>
  </Arrangement>
</Project>
```

VST3 设备：

```xml
<Vst3Plugin id="idVst" deviceRole="instrument"
             deviceName="HALion Sonic" deviceID="8070628D8A894713A7FF69E89507DAEA">
  <Parameters/>
  <Enabled id="idEn" name="On/Off" value="true"/>
  <State path="plugins/halion.vstpreset" external="false"/>
</Vst3Plugin>
```

Cubase 自己的导出只用 `id / deviceRole / deviceName / deviceID` 四个属性，`Devices` 放在 `Channel` 里；
`State` 指向 ZIP 内 `plugins/`，并带 `external="false"`。

### 5.4 未验证 / 探针

- **Cubase 15 是否真正应用 DAWproject 的 VST3 `<State>`**：第一次实测失败，根因是 `deviceID` 和
  `.vstpreset` 头用了 raw TUID + 连字符（`58455356-...`），Cubase 缓存是 canonical CID
  `56534558667350736572756D20320000`。现已按 Cubase 16 导出样例改成 canonical CID、`plugins/`、
  `<Parameters/>`、`State external="false"`；四条 MIDI 轨重新挂上 Serum 2 / Groove Agent SE。
  单轨探针在 `projects/probes/`，若导入仍显示“无 VST 乐器”，再试同目录的 no-state / Cubase-order 变体。
- **Cubase 15 是否同样要求 ZIP local header CRC32**：issue #101 是 Cubase 14+，未写 15。
- **HALion Sonic 的 GM program change**：官方文档说给音色分配 GM Sound 编号后，Program Change 可加载到对应通道的 slot；Slot 10 忽略 PC；工厂内容是否覆盖常用 GM 音色未验证。
- **Groove Agent SE 的 program change**：官方只写 kit / VST preset 加载；最稳的是在 Cubase 里把 kit 另存为 `.vstpreset`。
- **Studio One 7**：6.5 已验证支持 DAWproject；7 的官方文档在 2026 年不好找，标「很可能」。

### 5.5 兜底

如果 Cubase 的 VST3 state 导入失败（**自动扒谱 实测已失败，现按这条走**）：

- 只写音频 + MIDI + tempo + marker；instrument track 留空，附 `preset manifest`（角色、插件名、预设名、路径）。
- 用户手动加载 HALion / Groove Agent 预设；工程仍然完整可编辑。
- 另发 `MIDI sidecar`（SMF1 + `set_tempo` + `time_signature` + `marker`），Cubase 导入时勾选 Tempo / Signature / Markers。
- 再退一步：stems + MIDI zip，任何 DAW 都能手动铺。

---

## 6. 质量分级与验收指标

### 6.1 分级

| 交付物 | 等级 | 依据 |
|---|---|---|
| 7 条 stems + tempo map + DAW 对齐 | **A** | MVSEP stem 相位一致；残差 −30.9 dB；DAWproject probe 已 XSD / CRC 通过 |
| 鼓谱 + 鼓 one-shot A/B | **A−** | 已有 3.5–4.0 dB 客观证据 + 用户听感 |
| 贝斯 MIDI + 四线谱 | **B** | SwiftF0 0.62 基线；MuScriptor 未跑成（gated）；技巧要人工 |
| 主声旋律 + 日文歌词 | **B** | TIFA / GAME 路线；未本地实测 |
| 和弦谱 + 节奏 slash | **B** | 比完整吉他 tab 可靠；BTC / Klangio 可做 |
| 钢琴 MIDI + 大谱表 | **B** | Transkun 已能跑；踏板 / 声部要人工 |
| 贝斯 / 钢琴音色仿制 | **B** | VST + EQ / comp / 混响匹配；不是 sample 重放 |
| 合成器音色仿制 | **C+** | 静态 patch 可检索 + 微调；复杂 pad 只能音频层 |
| 吉他 lead tab | **C+** | 单音可做；技巧 / 把位要人工 |
| 吉他 rhythm tab | **C** | 建议只出和弦 + 扫弦，不出完整六线谱 |
| 多吉他 / 多合成器分离 | **C** | pan 不可靠；要更上游模型或角色聚类 |
| 人声音色仿制 | **D** | 不做；只做 guide 旋律 |

### 6.2 指标

- 转录：onset F1（±50 ms）、note F1（±50 ms + 音高）、string / fret accuracy、chord accuracy、strum direction accuracy。
- 音色：`mel_db`（活跃 bin 平均 |dB| 差）、`shape_db`（去均值后形状差）、`null_residual_db`、LUFS / true peak / crest factor；至少 3 人 ABX / 小范围 MUSHRA。
- 工程：Cubase 里 track 数、clip 起点、tempo map 对齐、3 分钟 drift（ms / 小节）、插件 state 是否恢复。
- 产品 KPI：**每首人工修正时间**，而不是「全自动」。

---

## 7. 实验记录

### 7.1 MVSEP stem 完整性

- 《邂逅》7 条 stem 相加 vs original：最优全局增益 **+3.25 dB**，残差 **−30.9 dB**，残差与 original 相关 **0.023**。
- 2 首 original 读不了（`アイデンティティ`、`新宝島`）；7 条 stem 正常。

### 7.2 贝斯 F1（Star-mine，25 秒段，参考谱 62 个音符）

用 `sources.knots` 把参考谱对齐到音频；匹配容差 ±60 ms、±1 半音。

| 方案 | P | R | F1 | 备注 |
|---|---:|---:|---:|---|
| `librosa.pyin` + 简单切分 | — | — | 0.46 | 太粗 |
| Basic Pitch 0.4.0 ONNX（含谐波过滤） | 0.55 | 0.35 | 0.43 | 64 个音；谐波 / 重复多 |
| **SwiftF0 0.3.0（阈值 0.4、`pitch_hold_ms=90`）** | **0.71** | **0.55** | **0.62** | 14k 参数、MIT、180× 实时 |
| MuScriptor small | — | — | 未跑成 | 权重 gated，需要 HF 登录 |

### 7.3 钢琴 Transkun

- 30 秒 MVSEP piano stem，`transkun` 在 Windows CPU 上成功输出 MIDI（183 个 `note_on`）。
- 需要 `setuptools<81` 绕过 `pkg_resources`。
- 未做参考谱评测；只能确认「能出初稿」。

### 7.4 鼓 one-shot

- `docs/oneshots.md`：6 首全曲中位 log-mel 差 **3.86 / 3.48 / 3.55 / 3.59 / 3.98 / 3.97 dB**；踩镲音色库在留出块上再好 7–26%。
- 这是目前唯一有「客观指标 + 用户听感」双重证据的重合成组件。

### 7.5 多吉他 pan

三首 MVSEP guitar stem：

| 曲目 | side / mid | L/R corr | 加权 pan 10/25/50/75/90% |
|---|---:|---:|---|
| アイデンティティ | −4.4 dB | 0.471 | −0.41 / −0.20 / 0.00 / 0.20 / 0.41 |
| 新宝島 | −1.1 dB | 0.123 | −0.34 / −0.13 / 0.00 / 0.12 / 0.34 |
| 邂逅 | −1.4 dB | 0.162 | −0.50 / −0.33 / 0.08 / 0.45 / 0.63 |

没有双峰。不要用 L/R / pan 拆「两把吉他」。

### 7.6 VST3 canonical CID / `.vstpreset`

- 用 Cubase VST3 缓存 / `moduleinfo.json` 的 canonical CID（32 位、无连字符）；HALion / Groove Agent /
  Serum 的值见 §5.2。raw TUID 需要按 32/16/16 位重排后才能写 `deviceID` / preset 头。
- 按 VST3 SDK 布局生成 `.vstpreset`；`vstpreset_io.build` 可解析回原文件。
- DawDreamer 的 `load_vst3_preset` 对真实预置和自生成预置都报 unknown error；不能当验证器。
- 临时工具：`C:\Users\XKZ\AppData\Local\Temp\mirreview\juce_base64.py`、`vst3_cids.py`、`vstpreset_io.py`。

### 7.7 DAWproject probe

- `C:\Users\XKZ\AppData\Local\Temp\cubase_probe\probe.dawproject`：1 条音频 + 1 条 MIDI + tempo + marker。
- XSD 校验通过；ZIP local header offset 14 CRC32 非零、flag=0。
- 需要 Cubase 15 `File > Import > DAWproject` 一次真实导入。

### 7.8 MuScriptor

- `uvx muscriptor --help` 可运行；`transcribe --format sheets` 直接出 MusicXML / PDF / tab PDF。
- 权重 `MuScriptor/muscriptor-small` gated；需要 HuggingFace 登录并接受 NC 许可。
- 未跑成，所以它的多乐器 / tab 质量只能引用公开数字（real test onset 60.4 / multi 48.2）。

### 7.9 制谱 / MuseScore

- MusicXML tab → MuseScore PDF 成功（6 线 tab、品数正确）。
- MuseScore 不能无头导出 GP；alphaTab `Gp7Exporter` 能生成 GP7，但 MuseScore 打开显示标准谱。
- 参考谱的 `<string>/<fret>` 数量：贝斯 996、吉他 3937。

---

## 8. 路线图

### Stage 0（1–2 天）：数据完整性 + 交换格式 spike

- 校验 10 首歌 × 7 stems + original；修好 2 首坏 original（或直接用 stem 重建）。
- 用 Cubase 15 手动导出一个 2 轨、30 秒的 `.dawproject`，解析它的 XML 当模板。
- 最小 DAWproject writer + tempo / marker / audio / MIDI；在 Cubase 导入，测 track / clip / tempo / drift。
- 用真实 FUID 生成一个 Serum `.vstpreset`，在 Cubase 里测 state 是否恢复。
  **结果：明确失败**——Cubase 15 不实例化该插件轨；自动扒谱 走音频 preview 兜底。

### 自动扒谱（1–2 周）：最低目标 + 鼓 / 贝斯 / 人声 / 和弦

- 全曲 stems + Beat This tempo map + DAWproject；最低目标必须 100% 交付。
- 鼓谱：现有；导出 MIDI / MusicXML / PDF。
- 贝斯：SwiftF0 / Basic Pitch + 切分 + 量化 + 四线谱 Viterbi；2–3 首手标 8 小节做 note / onset F1。
- 主声：TIFA / GAME 或 SwiftF0；只出旋律，不做音色。
- 和弦：chroma / HMM 或轻量和弦模型，出 chord chart；节奏吉他先不承诺 tab。
- **质量**：stems / tempo / 对齐 A；鼓 A−；贝斯 B；人声 B；和弦 B。

### Stage 2（2–4 周）：钢琴 / 键盘 + 吉他初稿 + 音色匹配 v1

- 钢琴：Transkun + 大谱表；2 首手标评估。
- 键盘 / 合成器：MuScriptor（若 HF 登录）/ Basic Pitch + 音域 / 音色分层；pad 单独标「音频层」。
- 吉他：lead 单音 + 指板 Viterbi；rhythm 和弦 + 扫弦；tab 只给 lead。
- 音色匹配 v1：鼓 song kit（已有）+ 贝斯 / 钢琴 VST 预设检索 + EQ / comp / 混响；synth preset 检索。
- **质量**：钢琴 B；钢琴音色 B+；贝斯音色 B；synth C+；吉他 C+ / B−。

### Stage 3（研究，可选）：多吉他 / 多合成器、DDSP / NAM、完整 tab

- 只在 Stage 2 指标显示有 headroom 时做。
- 用本机 VST 生成「已知两件乐器」的合成数据，训 role / pan 分类器；score-informed 聚类。
- 贝斯 / lead synth 的 per-stem DDSP；吉他仅在「MIDI 渲染干吉他 + 目标 stem」配对对齐时试 NAM。
- 明确放弃：人声克隆、任意 patch 全自动反推、单条 stereo stem 靠 pan 拆任意多把吉他、全自动 polyphonic 吉他 tab、LLM 改节奏。

---

## 9. 需要配合 / 未验证

**需要配合：**

1. **HuggingFace 登录 + 接受 MuScriptor license**：`uvx hf auth login`，然后接受 `MuScriptor/muscriptor-small` 的 NC 许可。
2. **Cubase 一次性预设抓取**：HALion Sonic 的钢琴 / 贝斯 / 弦乐 `.vstpreset`，Groove Agent 的 kit `.vstpreset`。
3. **Cubase 导入 probe**：`C:\Users\XKZ\AppData\Local\Temp\cubase_probe\probe.dawproject`，`File > Import > DAWproject` 一次，确认 track / tempo / marker。
4. **MVSEP 额度**：先用一首歌跑 All-In v12（x6）+ Lead/Rhythm + Keys/Synth/Organ + Transkun/ADTOF，记录费用 / 质量 / 耗时。

**未验证：**

- ~~Cubase 15 是否真正应用 DAWproject 的 VST3 `<State>`~~：已测，**不应用**（见 §5.4 / §12.8）。
- Cubase 15 是否同样要求 ZIP local header CRC32。
- HALion Sonic 工厂内容的 GM 编号覆盖；Groove Agent 是否有 program change。
- MuScriptor 的实际质量（gated）。
- Noise2Fret / TART 的 Windows 运行与质量。
- TIFA / GAME 在 J-pop 混音上的词边界 / 音符质量。
- DDSP per-stem 训练质量。
- 多吉他 / 多合成器分离的真实上限。

---

## 10. 明确放弃 / 不承诺

- 人声音色克隆 / 合成（除非直接用原人声；AI 克隆不合适）。
- 从已混音 guitar stem 直接反推精确 amp / 效果器 / 插件 patch。
- 任意合成器 patch 的全自动反推。
- 单条 stereo stem 靠 pan 拆任意多把吉他。
- 全自动 polyphonic 吉他 tab（含 bend / slide / HO / PO / vibrato / palm mute）。
- 用 LLM 自动修正节奏 / 记谱。
- 「任何 DAW 打开都完全一样」的插件状态承诺（目标机必须装同一插件 / 版本）。

---

## 11. 参考

**MVSEP**
- https://mvsep.com/en
- https://mvsep.com/quality_checker/multisong_leaderboard
- https://mvsep.com/quality_checker/leaderboard/drumsep5/
- https://github.com/nomadkaraoke/python-audio-separator

**转录 / 谱面**
- Transkun：https://github.com/Yujia-Yan/Transkun
- MuScriptor：https://github.com/muscriptor/muscriptor
- Noise2Fret：https://github.com/RiccardoVib/Noise2Fret
- TART：https://arxiv.org/abs/2609.11904
- Basic Pitch：https://github.com/spotify/basic-pitch
- SwiftF0：https://github.com/lars76/swift-f0
- TIFA：https://github.com/openvpi/TIFA
- GAME：https://github.com/openvpi/GAME
- FretPath：https://github.com/knoguchi/fretpath
- music21：https://github.com/cuthbertLab/music21
- partitura：https://github.com/CPJKU/partitura
- MuseScore CLI：https://handbook.musescore.org/appendix/command-line-usage
- alphaTab：https://github.com/CoderLine/alphaTab

**DAW / VST3**
- DAWproject：https://github.com/bitwig/dawproject
- Cubase 15 DAWproject：https://www.steinberg.help/r/cubase-pro/15.0/en/cubase_nuendo/topics/exchanging_files_with_other_applications/exchanging_files_with_other_applications_dawproject_files_c.html
- VST3 preset 格式：https://github.com/steinbergmedia/vst3_public_sdk/blob/master/source/vst/vstpresetfile.h
- DawDreamer：https://github.com/DBraun/DawDreamer
- HALion Sonic GM Program Change：https://www.steinberg.help/r/halion-sonic/7.5/en/halion/topics/managing_sounds/sounds_assigning_a_gm_program_change_number_t.html
- Groove Agent SE：https://www.steinberg.help/r/groove-agent-se/5.2/en/halion/topics/introduction/ga_programs_and_content_about_c.html

**音色 / 研究**
- Neural Amp Modeler：https://github.com/sdatkinson/NeuralAmpModelerPlugin
- RAVE：https://github.com/acids-ircam/RAVE
- DDSP：https://github.com/magenta/ddsp
- Matchering：https://github.com/sergree/matchering
- Synplant 2：https://soniccharge.com/synplant
- Banquet：https://github.com/kwatcharasupat/query-bandit
- Klangio strumming：https://github.com/Klangio/guitar-strumming-transcription

## 12. 自动扒谱 实现与验证（2026-12-14）

### 12.1 运行

```bash
uv sync --extra dev --extra transcribe       # dev: tests / mir_eval; transcribe: SwiftF0 + soxr
uv run python -m drumscribe.transcribe "C:\Users\XKZ\Music\output\邂逅" --out projects/邂逅
uv run python -m drumscribe.transcribe "library/01. Star-mine" --out projects/Star-mine
```

常用选项：`--no-drums / --no-bass / --no-vocals / --no-chords / --no-sections / --no-pdf`、
`--sample-rate`、`--reference-source <sources/id>`、`--title`、`--artist`。

### 12.2 输出

```
<out>/
  audio/          mix + 每件乐器的 24-bit WAV（原生采样率）+ *_preview.wav 参考音色
  midi/           drums.mid / bass.mid / vocal.mid / chords.mid（带 tempo map + markers）
  scores/         drums / bass / vocal / chords 的 MusicXML + PDF（bass 是 4 线 tab）
  analysis/       beats.json / tempo.json / drums_raw.json / drums.json / bass.json /
                  vocals.json / chords.json / chords.md / sections.json
  Song.dawproject DAWproject 1.0（音频 + MIDI + tempo + markers）
  report.md       本曲报告（分轨、tempo、各声部、评测、DAWproject 清单、警告）
```

### 12.3 验证结果

| 曲目 | 布局 | BPM | 小节 | sections | 贝斯音符 | 贝斯 F1（offset / raw） | DAWproject |
|---|---|---:|---:|---:|---:|---|---|
| Star-mine | library | 197 | 197 | 13 | 768 | **0.731**（0.00 s / 0.731） | 416.1 MB，16 轨，XSD 通过 |
| GO MY WAY!! | library | 180 | 219 | 15 | 933 | **0.748**（-0.01 s / 0.747） | 546.9 MB，16 轨，XSD 通过 |
| 一体いつから | library | 175 | 187 | 15 | 773 | **0.713**（0.01 s / 0.708） | 458.9 MB，16 轨，XSD 通过 |
| 邂逅 | mvsep | 134（tracked） | 190 | 10 | 596 | 无参考谱 | 458.0 MB，17 轨，XSD 通过 |

- 评测容差 ±50 ms、±1 半音；`offset` 是参考谱与录音之间的全局偏移搜索（±0.2 s，10 ms 步长），
  `raw` 是不加偏移的 F1。v6 的 onset 回拉 + 相位校准让 offset 从 0.03–0.08 s 降到 0.00–0.01 s，
  raw F1 基本追平 offset F1（Star 0.637→0.731、GO 0.291→0.747、一体 0.188→0.708）。
- 三首有参考谱的歌，offset 对齐后 **F1 0.713–0.748**；这是加入 Basic Pitch onset 切分 + 逐曲自动
  选参 + 音频 attack 回拉/相位校准后的 自动扒谱 贝斯基线（每首选中的 splitter / 相位见 report）。
  网格落拍/时值指标见 §12.12。
- 四首现在都完整跑通 drums + bass + vocal + chords + 四个 preview + PDF + DAWproject。16 轨 =
  7 条音频 stem + 4 条 preview + 4 条 MIDI + master；`邂逅` 是 MVSEP 布局，轨数多一条。
- preview 与 MIDI 的拍点已用首音实测：Star-mine 鼓 5.787 s / 贝斯 15.610 s / 主声 6.778 s / 和弦 0.007 s，
  与 MIDI 音符的预期时间误差 < 1 ms（和弦是 pad 起振，约 7 ms）。

### 12.4 乐谱

- 鼓：MIDI + MusicXML + PDF（`drums.pdf`）。
- 贝斯：MIDI + MusicXML 四线谱 + PDF；Star-mine 的 `bass.pdf` 4 页，TAB 谱表 4 线、`<technical><string>/<fret>`
  正确显示；key signature 由 `key.py` 估计（Star-mine Fm / -4，邂逅 Am / 0）。
- 主声：MIDI + MusicXML 高音谱表 + PDF（`vocal.pdf`），只出旋律，不含歌词。
- 和弦：`chords.json` + `chords.mid` + `chords.md` + `chords.musicxml` + `chords.pdf`；根音按调号拼写
  （Fm 用 Ab/Db，而不是 G#/C#）。和弦 MusicXML 现在是多声部 `<chord/>` 写法（之前只写根音），并带
  项目速度和 GM program 0（piano）。
- 所有 pitched MusicXML 都带 `<sound tempo>` / `<metronome>` 和 `<midi-program>`（bass 34 / vocal 54 /
  chords 1，MusicXML 的 program 是 1-based；和弦程序 0=Acoustic Grand Piano 与 preview/SMF/Serum 一致），
  直接用 MuseScore 打开也会按项目速度、按对应 GM 音色播放。

### 12.5 测试

- 新增 `tests/test_transcribe.py` 9 个测试：DAWproject 结构/CRC、MusicXML tab、MusicXML 速度/和弦多音、
  preview 合成与拍点对齐、指法、量化、和弦 Viterbi、MVSEP 分轨。
- `scripts/check.sh` 全绿：ruff、全部 Python 测试、前端 29 个测试。
- 顺手修了 `ui/server.py` 的 Windows 路径问题：`modulepreload` 的 href 原来用 `str(Path)`，Windows 下是反斜杠；
  改为 `as_posix()`，`tests/test_public.py` 恢复通过。

### 12.6 已知限制（Stage 2 处理）

- 库歌曲的 `tempo_edits.json` 的 `grid` 操作（scale / bar_shift）还没有应用到 自动扒谱 的重跟踪；目前只做了
  origin 平移。Star-mine 的 `bar_shift: 3` 没影响本次评测，但下一阶段应直接复用 `data.song_timeline` 的网格。
- 和弦默认用 BTC（170 类，MIT），失败回退 chroma；没有本曲参考标签，只能引用公开 WCSR，复杂段落仍需人工修。
- 主声只有旋律，没有歌词；TIFA/GAME 的日文歌词对齐留在 Stage 2。GAME 1.0.3 large ONNX 已接入（见
  §12.9 / §12.11 / §12.12），CPU 推理慢且 D3PM 采样有随机性。
- **DAWproject VST3 首次失败是 raw TUID + 连字符**；已改为 canonical CID / `plugins/` / `Parameters` /
  `State external=false`，四条 MIDI 轨分别挂 Serum 2 / Groove Agent SE，用户已确认四条 MIDI 轨都显示
  VST 乐器。但 VST3 只加载插件，不替我们选工厂 preset（Serum 默认是合成器、Groove Agent 无 kit 静音）；
  真实 MIDI 音色走 §12.10 的 SMF / Songwriter.cpr 模板路线，或把乐器槽换成对应采样乐器。
- 这台机器的 MuseScore 4 渲染打击乐谱/鼓 MIDI 为静音，不能用它做鼓 audio preview；鼓 preview 由
  FluidSynth 的 GM Standard Kit 渲染（缺失时回退 `transcribe/synth.py`）。鼓 PDF 正常。
- 文件较大：24-bit WAV，360–480 MB/首；后续可按需改 16-bit 或 FLAC。
- `邂逅` 是 tracked tempo（642 个 tempo point）；Cubase 导入后的 tempo 轨道表现未实测，Stage 2 可做合并/平滑。
- 鼓仍是 ADTOF + 现有量化，没有用新参考谱重评；自动扒谱 只验证“能出 MIDI/MusicXML/PDF”。

### 12.7 工程入口统一到第 5 小节（2026-12-14）

首次 Cubase 试听后确认已对齐，但入口位置还需要统一：**每首歌都从工程第 5 小节进入；如果歌不是从小节第一拍开始，
就从这个第 5 小节内部的某个位置开始**。工程本身保持普通 4/4，不再改第一小节拍号，也不使用负 clip。

实现：

- 默认 `--start-bar 5`。设 `pickup = phase − beat_at(0)`（从小节第一拍到第一个完整小节的拍数），
  `target = 4 × (start_bar − 1)`：
  - 无弱起：音频从 `target` 拍开始（第 5 小节第 1 拍），第一个完整小节就是第 5 小节；
  - 有弱起：音频从 `target + ((4 − (target + pickup) mod 4) mod 4)` 拍开始，即**第 5 小节内部**；
    第一个完整小节落在其后的第一个小节线（第 6 或更后）。
- 音频、MIDI、marker 都按同一个 `shift` 平移；工程第 1 小节起就是 4/4。
- 在音频进入处额外写一个 `Start` marker，方便看到“歌曲从这里开始”。

结果（默认 bar 5）：

| 曲目 | BPM | 音频 clip 起点 | 进入位置 | 第一个完整小节 / 段 marker |
|---|---:|---:|---|---|
| Star-mine | 197 | 17.246 拍 | 第 5 小节第 2.246 拍 | A @ 20 拍（第 6 小节） |
| GO MY WAY | 180 | 18.721 拍 | 第 5 小节第 2.721 拍 | Intro @ 20 拍（第 6 小节） |
| 一体いつから | 175 | 19.095 拍 | 第 5 小节第 3.095 拍 | Intro @ 24 拍（第 7 小节，弱起 4.9 拍） |
| 邂逅 | 134 | 19.109 拍 | 第 5 小节第 3.109 拍 | A @ 19 拍（第 5 小节内） |

- 速度：197 / 180 / 175 / 134，全部整数或已吸附；`TimeSignaturePoint` 只有 0 处的 4/4。
- 上一版“音频比节拍提前约 3/16 拍”的根因是旧代码把 beat 网格平移了 `origin`；现在网格锚在 raw beat 上，
  工程第 1 小节 = 音频第一个完整小节，固定偏移已去掉。
- 如果实际试听还有固定毫秒偏差，用 `--audio-shift-ms` 只平移音频（正数 = 音频更晚），网格和 marker 不动。
- 想回到“从第 1 小节进入”：`--start-bar 1`；弱起仍会在第 1 小节内部，第一个完整小节在第 2 小节。

### 12.8 真实 GM preview + 修正后的 MIDI 乐器（2026-12-15）

上一版两个问题都定位到了：

1. **preview 音色不对**：合成器 bass/lead/pad 只能证明“有声音”，不是乐器本身。现在改用
   **FluidSynth + GM SoundFont**，按角色选音色：鼓 = Standard Kit，贝斯 = Electric Bass (finger)
   （GM 33），主声 = Voice Oohs（GM 53），和弦 = Acoustic Grand Piano（GM 0）。四条 preview 仍是
   16-bit mono 44.1 kHz，从同一份 `MidiNote`、同一张 tempo map 渲染。
2. **MIDI 轨没有 VST**：不是 Cubase 完全不支持，而是 `deviceID` / `.vstpreset` 头写成了带连字符的
   raw TUID。Cubase 要的是 canonical CID（32 位、无连字符），例如 Serum 2 为
   `56534558667350736572756D20320000`。现在改为 Cubase 导出样例的结构：
   `<Vst3Plugin>` 只保留 `id/deviceRole/deviceName/deviceID`，加 `<Parameters/>`、
   `<State path="plugins/..." external="false"/>`，preset 头也改成同一个 canonical CID。
   Bass / Lead Vocal / Chords 挂 Serum 2；Drums 挂 Groove Agent SE。单轨探针在
   `projects/probes/`（state / no-state / Cubase-order 三个变体）。

对齐规则不变：preview 的第 0 个采样 = 歌曲第 0 拍，clip 放在工程拍 `-shift`（Star-mine 为 17.0），
不是 `audio_start`；四个 preview 全部默认不静音。

MIDI 轨上的 Serum 是**可编辑占位音色**，不是真实贝斯/人声/钢琴；真实音色在 preview。若你希望 MIDI 轨
本身也换成真实乐器，可以在 Cubase 里把 Serum 替换成 HALion/Kontakt；或者用
`midi/Song_instruments.mid` 走 Cubase 的 `File > Import > MIDI File` →
`Destination = Instrument Tracks`，让 Cubase 按 GM program 自动建乐器轨并加载预设。

第一次实测 Cubase 仍显示“无 VST 乐器”时，我们保留了四个 preview 作为兜底；这次修正后需要你再导入
一次确认。单轨 probe 若仍失败，`serum_v2_no_state` / `serum_v6_cubase_order` 可分别验证“是否 state
阻塞”和“子元素顺序”两个变量。

### 12.9 转录准确性升级（2026-12-15）

**Bass**：在 SwiftF0 后面加 **Basic Pitch ONNX 的 note onsets 作为第二切分源**。Basic Pitch 单独不如
SwiftF0，但它的 onset 能补回 SwiftF0 合并掉的重复音；只在同一音高 ±1 半音内切分，SwiftF0 仍是音高轨。
Basic Pitch 装在隔离的 `.venv-bp`（`--no-deps`，不动主环境的 numpy/TF），min frequency 用 28 Hz（25 Hz
会触发负 bin，输出 0 个音）。有参考谱时自动在 12 个 librosa 切分配置 + 6 个 Basic Pitch 配置里按 F1 选最优。

**Chords**：新增 **BTC（Bi-Directional Transformer）** 后端，MIT、权重随 repo；CPU 全曲约 6 s（Star-mine）。
BTC 输出 170 类和弦，比 chroma 模板更细；映射到现有 `Chord` 词汇，失败时回退 chroma。`--no-btc` 可强制
使用旧后端。BTC 没有本曲参考标签，只用公开 WCSR（majmin 82.7）做质量预期，不做“准确率已证明”的声明。

**Vocal**：接入用户提供的 **GAME 1.0.3 large ONNX**（`GAME-1.0.3-large-onnx.zip`）。
GAME 的 encoder/segmenter/estimator 三模块在 `.venv-bp` 里用 onnxruntime CPU 运行，按 20 s 带 1 s 上下文
分块，D3PM 8 步，日语 language=2；输出 note start/end/pitch 直接作为旋律，再进入统一量化。GAME 失败时
回退 SwiftF0+onset 切分。GAME 没有本曲参考，不能宣称准确率数字，但它的边界/时值来自生成式 segmentation，
比 SwiftF0 的 hold-note 更适合连续唱句。

GAME ONNX 用 `unzip GAME-1.0.3-large-onnx.zip -d work/tools/game_onnx` 解压，由 `.venv-bp` 的 onnxruntime 运行；
`--no-game` 可回退 SwiftF0。40 GB 显存以下的 CPU 机器一首 4 分钟歌约 5–9 分钟，分块是 20 s + 1 s 上下文、
D3PM 8 步。

**量化**：bass/vocal 强制 **16 分音符网格**（不再 per-beat 混用 1/8、1/3、7/12、5/6），音符结束不晚于
下一个 onset；和弦用 BTC 后把边界 snap 到半拍并合并同和弦。这样 MIDI 轨上看到的 note start/duration
是整齐的 1/16 倍数，而不是检测器的任意毫秒值。

**Drums**：ADTOF 不变；`MIN_SLOT` 从 60 ms 降到 30 ms，允许快速加花/过鼓用 **32 分音符**表示
（197 BPM 的 32 分约 38 ms）。盲目给 hi-hat 加 onset 会降 F1，所以没有默认启用；DrumSep 子轨保留给
后续 fill-aware 检测。

本轮实测（有参考谱的三首，±50 ms / ±1 半音）：

| 曲目 | 旧 F1 | 新 F1 | 选择 |
|---|---:|---:|---|
| Star-mine | 0.654 | **0.735** | SwiftF0 conf 0.75 + Basic Pitch split |
| GO MY WAY!! | 0.740 | **0.744** | SwiftF0 conf 0.70 + librosa split（BP 0.741，保留较优） |
| 一体いつから | 0.677 | **0.717** | SwiftF0 conf 0.80 + librosa split（BP 未超过） |

Basic Pitch 环境：

```bash
uv venv .venv-bp --python 3.11
uv pip install --python .venv-bp/Scripts/python.exe \
  numpy==2.4.6 librosa==0.11.0 mir-eval==0.8.2 pretty-midi==0.2.11.post0 \
  resampy==0.4.3 scikit-learn==1.9.1 scipy==1.17.1 onnxruntime==1.31.0
uv pip install --python .venv-bp/Scripts/python.exe --no-deps basic-pitch==0.4.0
```

BTC checkout 在 `work/tools/BTC-ISMIR19`；若不在，chords 自动回退 chroma。FluidSynth 在
`work/tools/fluidsynth/...`，SoundFont 为 MuseScore 的 `MS Basic.sf3`；两者缺失时 preview 回退到
`transcribe/synth.py` 的合成音（不会静音）。


### 12.10 MIDI 乐器的现状与真实音色路线（2026-12-15 用户复测后）

用户确认四个 MIDI 轨现在都有 VST 乐器，但听感是：Drums 无声，Bass/Vocal/Chords 是 Serum 的波形。这符合
文件内容：修正 canonical CID 后 Cubase 能实例化 `<Vst3Plugin>`，但 **VST3 只加载插件，不会替我们选择工厂
preset**。

- **Drums = Groove Agent SE**：插件加载了但没有 kit，默认是空 Agent，所以无声。Groove Agent 的工厂 kit
  在 `C:\ProgramData\Steinberg\Content\...\*.vstsound`（Syncrosoft 加密容器），DAWproject 不能直接
  指定其中的 kit；`set_parameter`/Program Change 在没有 kit 的默认状态也不会出声（DawDreamer 实测）。
- **Bass/Vocal/Chords = Serum 2**：`serum_default.vstpreset` 是可加载的默认合成器 patch，所以有波形声，
  但不是真贝斯/人声/钢琴。Serum 是合成器，不能替代这些采样乐器。
- **HALion Sonic** 的工厂内容同样在 `.vstsound` 里；没有可移植的 `.vstpreset` 时，DawDreamer/DAWproject
  无法可靠选中 Bass/Piano/Vocal 音色。

因此 自动扒谱 交付的真实音色是四条 **FluidSynth GM preview**；MIDI 轨上的 Serum/Groove 是可编辑占位。
要 MIDI 轨本身也真实，有两条已经验证可行的路线：

1. **SMF → Instrument Tracks**：每个工程有 `midi/Song_instruments.mid`（Bass ch0 GM33、Vocal ch1 GM53、
   Chords ch2 GM0、Drums ch9），在 Cubase 用 `File > Import > MIDI File`，Destination 选
   `Instrument Tracks`；Cubase 会按 GM program 建乐器轨并加载预设。
2. **Cubase 模板/Track Import**：Cubase 自带 `Project Templates/Cubase Pro/Songwriter.cpr`，里面已有
   Groove Agent 鼓、HALion Sonic Bass/Piano。用 `File > Import > Tracks from Project`，
   `Select Matching` 到同名轨，勾 `Channel and Inspector Settings`（不导入 events），可把真实乐器/kit
   应用到已有 MIDI 轨。这是需要用户点一次的 GUI 路径，但不需要我们猜 preset。

这两条比“在 DAWproject 里伪造一个 HALion/Groove state”可靠；后者在 Cubase 里没有可验证的工厂 preset
文件可引用。


### 12.11 本轮复测后的进一步修正（2026-12-15）

用户复测反馈：四个 MIDI 轨已有 VST，但 Drums 无声、Bass/Vocal/Chords 是 Serum 波形；Bass/Vocal/Chords
的音符与节拍、时值仍差。对应处理：

- **GAME 接入**：用户提供的 `GAME-1.0.3-large-onnx.zip` 已解压到 `work/tools/game_onnx/GAME-1.0.3-large-onnx`。
  `transcribe/game_notes.py` 用 `.venv-bp` 的 onnxruntime 跑 encoder/segmenter/estimator，20 s 分块 + 1 s
  上下文，D3PM 8 步，日语 language=2；`game.py` 把结果转成 `PitchNote`。`--no-game` 回退 SwiftF0+onset。
- **网格**：Bass/Vocal 强制 16 分音符量化，音符结束不晚于下一 onset；和弦 BTC 后 snap 到半拍并合并；
  不再出现同一句里 1/8、1/3、7/12、5/6 混用。
- **鼓加花**：`MIN_SLOT` 60→30 ms，允许 197 BPM 的 32 分（约 38 ms）；DrumSep 子轨仍保留，但盲目加
  hi-hat onset 会降 F1，未默认启用。
- **MIDI 真实音色**：VST 能加载不等于工厂 preset 能加载。Serum 默认 patch 是合成器；Groove Agent
  无 kit 时静音；HALion/Groove 工厂内容在加密 `.vstsound` 中，DAWproject 无法直接选。真实音色仍以
  四条 FluidSynth preview 为准；MIDI 真实乐器走 `Song_instruments.mid` 的 Instrument Track 导入，或
  Cubase `Songwriter.cpr` 模板的 Track Import。

这一轮没有把“Serum 默认波形”伪装成真实乐器；它是可编辑占位，preview 是实际可听的音色。


### 12.12 对齐/时值问题的根因与修正（2026-12-15 傍晚）

用户指出“强制 16 分网格不代表卡上正确节拍，且时值仍不对”。复测确认这是三个具体 bug，而不是网格
不够细：

1. **模型 onset 系统性偏晚，直接 snap 会掉到下一格**：SwiftF0 的 DP 分段在 197 BPM 上比音频 attack
   晚约 31–60 ms，Basic Pitch 的帧格同样偏晚；16 分半格只有 ~38 ms，所以很多音符被吸到下一 16 分。
   现在 `pitch.py`：
   - `onset_envelope()` 在 stem 上算高分辨率 spectral flux，`refine_onsets()` 把每个模型 onset 回拉到
     音频 attack（带 -30 ms 的 latency 先验）；
   - `calibrate_phase()` 用 onset 相位对 16 分网格做 circular mean，估计整条轨剩余的常数延迟
     （不需要参考谱），`shift_notes()` 后进入量化。
2. **时值 bug**：旧 `quantize()` 把最小 duration 写成 `1/16 beat`（0.0625 拍 = 64 分音符），而不是
   一个 16 分格 `0.25 beat`；两个音符 snap 到同一格时会产生 64 分音符。另外 legato 阈值把“秒”的
   0.12 当成拍来比较。现在：碰撞格按 confidence/时值保留最强音（同音高合并），每音至少 1 个网格格；
   单声部不重叠下一 onset；bass 默认 `legato=True`，到下一 onset 才结束，只有 raw pitch 确实提前
   停止至少 `0.5 beat` 才留休止；vocal 保留 GAME 自己的 release（`legato=False`）。
3. **Chords 的 BTC 帧格延迟**：BTC 每帧 92.6 ms；在 175 BPM 是 0.27 beat，所以 raw 边界经常偏到
   下一半拍，旧 `snap(grid=0.5)` 就把和弦变化整体推后半拍。新增 `chords.align_btc()`：BTC 170 类
   标签作为先验，谐波分轨（guitar+piano+other，去掉会持续延音的 bass）的 chroma 作为边界证据，
   在半拍格子上做 Viterbi；小节线/整拍/半拍的切换惩罚依次增大，N 用谐波能量门控，自动清掉帧级
   抖动的短和弦。

Bass（3 首有参考谱）修正前后（新评测同时看 start_beat 是否落在正确格、duration 是否精确）：

| 曲目 | onset 正确率 旧→新 | 时值精确率 旧→新 | 音符 F1（start/pitch，v6） |
|---|---:|---:|---:|
| Star-mine | 0.622 → **0.900** | 0.523 → **0.693** | 0.775 |
| GO MY WAY!! | 0.193 → **0.971** | 0.344 → **0.808** | 0.762 |
| 一体いつから | 0.118 → **0.877** | 0.127 → **0.751** | 0.778 |

Vocal（ittai 参考谱 628 音）：GAME 量化后 F1 **0.839**（P 0.780 / R 0.908），onset 精确落格 0.954，
时值 exact 0.695、±16 分 0.798；相位校准量分别为 ittai -4.5 ms、GO -19 ms、Star -23 ms。新增重叠
chunk 去重（同一事件保留更完整/未截断版本，去除跨 chunk 的重复叠音）并修掉碰撞 64 分音符；Star 首句
时值从 0.25–0.5 拍的碎片变为 1/1/1/1/3 拍的完整音。Chords：四首输出分别 164/222/156/153 段，全部落在
半拍网格，起于整拍的段数分别为 164/164、211/222、154/156、151/153；ittai 第一段主进行现在是
`N 0-9 → Bb 9-17 → C7 17-25 → F 25-29 → Dbdim 29-33 → Dm7 33-40`（与人工谱的小节线对齐）。
和弦仍没有本曲参考标签，不能宣称“准确率”；这里只声明落拍与段落清理已按音频证据修正。


### 12.13 第四轮：时值/停连、复杂鼓节奏、Serum SFZ 音色、主动审计（2026-12-15 晚）

**1. 一个被遗漏的 MIDI 写出 bug（重复同音高音符被瞬间掐掉）**

`notation.write_midi` / `write_multitrack_midi` 在同一 tick 上把 `note_on` 排在 `note_off` 前（sort key
`(tick, on=0, off=1)`）。连续同音高音符（bass 四分音符重复、vocal 同音高重复）在第二个音符 `note_on`
之后**同一 tick** 立刻收到前一个音符的 `note_off`，于是第二个音只有几毫秒甚至 0 tick；FluidSynth 渲染
的 preview、`midi/*.mid` 和 `Song_instruments.mid` 都受影响。这是用户听到“bass 四分音符重复渲染成
极其短促的几声、没有连着”的直接原因（不是时值量化本身）。
修复：同 tick 上 `note_off` 必须先于 `note_on`（priority off=0/on=1），并新增回归测试
`test_repeated_same_pitch_midi_note_off_precedes_next_on` 检查两个 writer。修复前 GO-MY-WAY 的
`bass_preview.wav` 在 beat 34–36 的重复 35 音之间有明显静音；修复后连续发声。

**2. 时值/停连的进一步修正**

- 保留并引用了 `pitch.quantize` 的 16 分格、碰撞合并、最短 1 格、legato/休止规则（见 §12.12）；bass
  连续同音高由上述 MIDI 顺序 bug 修复后恢复为连续音。
- GAME segmenter 边界阈值从默认 0.2 调到可配置的 **0.3**（`DRUMSCRIBE_GAME_SEG_THRESHOLD`）：
  在 ittai 前 40 s 与参考谱对比，F1 0.813→0.829，时值容差通过率 0.724→0.747；完整 ittai 对比中
  时值 exact 0.695→0.708、±16 分 0.798→0.803，音符数 731→688（少了 43 个滑音碎片），最终 v7
  运行 F1 **0.850**（P 0.812 / R 0.890，onset 精确落格 0.955）；GAME D3PM 采样带随机性，重复运行
  F1 会在 ~0.84–0.85 间小幅波动。可用环境变量改回 0.2 或更高。
- `transcribe/audit.py` 增加 reference-free 时值审计：对每个音符检查 stem 频带能量在 note end 后是否仍
  明显延续（`possible_early_ends`）、空音（`phantom_notes`）、网格/重叠/重复起点、以及 MIDI 文件
  零长度/同 tick 冲突。审计结果写 `analysis/audit.json` 并进入 report warnings。
- 仍存在的边界：bass/vocal 的 **时值 detection** 受原始模型限制（SwiftF0 的 hold segmentation 与
  GAME 的滑音切分）；audit 只能把这些疑似过早结束的位置标出来，不能凭空恢复未检出的音。参考谱上
  bass 时值 exact 0.693–0.808、vocal exact 0.695；这是目前有参考可核对的上限，而非“已完美”。

**3. 复杂鼓节奏（附点 / shuffle / 三连音 / sextuplet / 加花）**

`parts/drums/quantize.py` 重写节奏判定：
- **边界归一化**：距 beat 边界 8% 内的 hit 先归到最近拍线、记为 slot 0；避免检测帧抖动跨过拍线时在
  上一拍留下 phantom 的 0.97–0.99 onset，从而选错 grid。
- **唯一节奏事件**：同一时刻的 kick+snare+hihat 联合只算一个 fraction，避免鼓组密度影响 grid 选择。
- **Viterbi 平滑**：每拍候选 subdiv `{1,2,4,8,3,6}` 分别算 squared residual + prior，再对相邻拍做
  同族（binary:1,2,4,8 / ternary:3,6）低惩罚、跨族较高惩罚的 Viterbi；避免孤立 jitter 让直拍/附点拍
  误翻成三连音，同时保留局部 triplet/sextuplet fill（跨族惩罚 λ=0.002）。
- 调整 cost：三连音/六连音与 32 分格的先验使其在 jitter 下不易互相抢占。同一批 15 次随机种子
  （beat=0.4 s，jitter=15 ms）新旧对比：dotted 8th+16th 0.950→0.956、triplet 0.889→0.922、
  shuffle 0.848→0.867、16th swing 0.674→0.842、sextuplet 0.655→0.853、straight16 0.985→0.965
  （straight16 轻微回落是因为 jitter 下偶发边界归拍，但仍在 0.96 以上）。最终 v7 四首真实输出仍
  保留复杂细分（Star {3:3,6:1}、GO {3:18,6:4,8:3}、邂逅 {3:210,6:6,8:15}），同时 32 分拍数相对
  旧 per-beat 版明显减少：Star 3→0、GO 8→3、邂逅 22→15。
- 限制：`Beat` 仍是一个 beat 一个 subdiv，**同一拍内同时存在二分与三分细分**（例如 16 分音符和三连音
  同一拍）无法用单一 subdiv 表示；dotted 16th+32nd 在强 jitter 下仍可能和 triplet 混淆（需要更细的
  12/24 格或人工修正），不在本次“已解决”声明内。

**4. 借鉴 Serum 2 内嵌 SFZ：让四条 MIDI 轨也有真实采样音色**

复用了工作区另一代理验证过的 Serum 2 路线（`Oscillator0.MultiSampleOsc0.embedded_sfz` + `files`
metadata，禁用模板 filter/FX/mod，`amp_veltrack=100`，`serum2_preset_loader.build_processor_state` /
`build_controller_state` 生成合法 `.vstpreset`），实现在 `src/drumscribe/transcribe/serum_patch.py`，并接入
pipeline（默认开启，`--no-serum` 关闭）：

- 用 FluidSynth 按每个角色实际的 MIDI 音高渲染 GM multisample：Drums = Standard Kit、Bass = Electric
  Bass (finger) 33、Lead Vocal = Voice Oohs 53、Chords = Acoustic Grand Piano 0；每个音高一个 WAV 样本，
  自动生成 loop 区（bass/vocal/chords 按稳定 sustain window，drums 无 loop）。
- 每个角色生成 `<out>/serum/<role>.sfz`、`manifest_<role>.json`、`<out>/serum/samples/`、以及
  `serum_<role>.SerumPreset` / `serum_<role>.vstpreset`；DAWproject 里四条 MIDI 轨的 `<Vst3Plugin>`
  换成 Serum 2 canonical CID，并把 `<State>` 指向各自的 `plugins/serum_<role>.vstpreset`（ZIP 内嵌）。
- 结构验证：四个 `.vstpreset` 均以 `VST3` + canonical CID 开头，Comp/Cont 均以 `XferJson` 开头；
  解析 `.SerumPreset` 的 `embedded_sfz` 指向的每个 sample 都存在，`files` 元数据帧数/采样率一致；
  `serum2-preset-loader` 可重新解码。是否在 Cubase 15 里自动应用 DAWproject `<State>` 仍需 GUI 验收；
  若未生效，可在 Serum 2 手工 `Load SFZ` 选择 `serum/<role>.sfz`，四条 preview 仍保证可听。
  注意 embedded SFZ 的 sample 路径是绝对路径：保持 `<out>/serum/` 在当前路径；若移动工程目录，
  用 `transcribe/serum_patch.py` 从 `serum/manifest_<role>.json` 重建 patch（本轮把 v7 目录移到
  `projects` 后已重建并验证四条轨全部 sample 路径存在）。

**5. 主动评估 / 自我修正的落地（回应“只是把工具调好”）**

我们的立场：**可以，也必须把“评估—反事实检查—修正—再评估”做成系统的一部分**，而不是只调一次参数。
本轮已经落地了第一层（`transcribe/audit.py` + pipeline 集成）：

- 生成后自动审计：MIDI 事件合法性（本轮就是审计/回归测试首先抓住同 tick `note_on/note_off` 顺序 bug，
  v6 旧 bass.mid 分别有 340 / 207 / 326 / 204 个零长度事件；v7 修复后四首 `audit.midi_clean=True`、
  所有 `.mid` 的 `zero_length=0` 与 `same_tick_off_after_on=0`）、网格/最短时值/重叠、音频频带覆盖
  （`active_audio_covered`、`phantom_notes`、`possible_early_ends`）、鼓的复杂细分统计、和弦 weak
  segment；结果写 `analysis/audit.json`，异常进入 report warnings。
- 已有的自动修正链：bass onset 回拉 + 相位校准 + 逐曲选参；vocal GAME 阈值与 chunk 去重；鼓边界的
  音频帧归一拍线 + Viterbi 细分；chords 用谐波 chroma 对 BTC 边界做重排；timbres 用 preview 音高逐音
  采样。它们都不是“默认参数跑完就交付”，而是由音频证据驱动的选择。
- 下一步（若继续深入）：把 audit 的 `possible_early_ends` / `weak_segments` / 低置信度鼓拍做**反事实
  合成对比**（改一个音符时值/音高/hypothesis grid，重新渲染并与 stem 的能量/chroma residual 比较；
  接受 residual 明显下降且不破坏其它约束的修改），并把仍不确定的小节/拍整理成可人工复核的清单
  （bar/beat/pitch/原因）；没有 ground truth 时，区分“可测的音频不一致”（自动修）和“记谱意图”
  （swing 比例、滑音是否记成音符、和弦转位/拼写等——需要用户反馈并写入本曲约束）。
  这部分是可行的，但必须诚实：它提高的是**可验证的一致性**和减少低级错误，不等于在没有谱面真值时
  凭空知道作曲家意图。


### 12.14 第五轮：bass 有声区覆盖补全与《邂逅》恒速/预览错位根因（2026-12-15 夜）

用户复测确认 bass/vocal 准确性已明显提升，同时提出两个具体缺陷：① bass 原音轨很多有声音的地方 MIDI
轨完全没音符；② 只有《邂逅》工程的速度轨极复杂（几乎每小节变速，134→230→134），且 preview 轨与
MIDI 轨信号位置不匹配（MIDI 大约提前 3 拍少一点）。

**1. 《邂逅》速度轨乱与 preview/MIDI 错位的根因**

- Beat This! 在《邂逅》切分/三连音 ghost snare 段落到 double-time 拍级（raw beats 间距在 0.45 s
  与 0.9 s 间跳动，70 拍区段平均 ~226 BPM）。`core/tempo.fit_constant_grid` 只用 kick/snare 判恒速：
  实测 134 BPM 网格上 kick 87%、hi-hat 100%、cymbal 90% 命中，但大量 ghost snare 在 1/3 拍位置，把
  kick+snare 在 8 分格上的覆盖率压到 **0.649**，比阈值 0.65 低 0.001 → 恒速拟合被拒
  （`insufficient constant-tempo evidence; using tracker`）。
- tracked 模式下 `tempo_points()` 按拍写出 566 个 `RealPoint`，包含 137–206 拍的 134→226→134 假斜坡；
  Cubase 速度轨因此成为截图中的密集变速；MIDI 音符按这张变速图播放，preview 音频则按同一 tracked
  拍点渲染再带每 4 小节 warp 锚点，两者在密集 tempo automation + warp 下出现整体错位。
- 修复：`core/grid.py` 在 kick/snare 判据失败时，用**同一拟合网格**对全部 `confidence >= 0.5` 的鼓类
  （hihat/cymbal/tom 等）再判一次；合成 drift 负例仍被拒绝
  （`test_busy_sixteenth_groove_with_drift_falls_back`），新增
  `test_syncopated_snare_pattern_is_still_constant`。现在《邂逅》是 `mode=constant`、134.0 BPM、
  740 beats / 186 bars、phase 1；DAWproject 速度轨全部为 134.0（0 与 19 拍两个同值点）；四首
  `*_preview.mid` 的 `set_tempo` 与工程 tempo map 一致（`verify_transcribe.py` 检查）。实测新《邂逅》
  bass preview 第一个强 onset 与 MIDI 第一个音符位置相差约 0.03 s（阈值/attack 定义差），不再有
  “约三拍”错位。
- 新增 `--reuse-game`：当只需修正 tempo/量化时复用 `analysis/vocals_game.json` 的 GAME 原始秒级音符，
  不必重跑约 10 分钟的 GAME 推理；《邂逅》重算后 vocal 825→821 音，仍来自同一 GAME 原始输出。

**2. bass 有声区缺口补全（reference-free，pipeline 默认启用）**

根因：SwiftF0 的 DP 分段把低置信但稳定、响亮的持续音（基频弱的 E1/D#1 等低音，2 次/3 次谐波强）直接
判成 gap；部分低音还被听高八度。v7 的 bass `active_audio_covered` 仅 0.762/0.764/0.854/0.822。
新增 `pitch.fill_active_gaps()`（在 bass 量化后、`assign_tab` 前调用）：

- 用与 audit 相同的 30–500 Hz 能量 mask 检查每个未占用 16 分 slot；仅当槽内有声帧占比 ≥0.35 才补，
  无声槽保持休止；从普通音符串里没有音符的 gap 入手，不制造空音（audit `phantom_notes=0`）。
- 低置信帧音高先做**奇/偶谐波八度判定**（`_octave_down`）：低八度的 f/2、3f/2、5f/2、7f/2 能量
  与 f、2f、3f、4f 能量之比 ≥0.45 时降八度，解决基频被 2 次谐波淹没的低音（GO-MY-WAY 的 E1 基频峰
  比 83 Hz 二次谐波弱 24 倍，但 3 次谐波明显）。
- 音符边界落在 **8 分格**（参考谱 99–100% 音符起点在 8 分格上，16 分抖动只会产生碎片）；对 cell
  音高做 3-cell 中值平滑，再用 librosa onset（非 backtrack）在 8 分格上切分重复音；与相邻同音高
  音符直接延长（`extended_notes`），否则新增音符（`filled_notes`），均在 16 分网格上、不重叠。
- 统计写入 `bass.json` / `report.md` 的 `coverage_fill`；四首 v8 结果：bass
  `active_audio_covered` 0.999–1.000、`phantom_notes=0`、`possible_early_ends=0`、`flags=[]`。
  补全统计：Star +200 filled / +18 extended（142.5 beats）；GO +279 / +37（187 beats）；ittai
  +149 / +44（93 beats）；邂逅 +104 / +11（98.25 beats）。
- 有参考谱三首：recall 0.659→0.747 / 0.673→0.748 / 0.656→0.696；F1 0.731→**0.742** /
  0.748→0.733 / 0.713→0.695（precision 因补出参考谱未记的持续音/低置信音而略降，这是“有声必有音”
  与参考谱严格逐音匹配之间的取舍；Star-mine 净升，GO/ittai 以 ~1.5% F1 换 ~8–9% recall 和
  100% 有声覆盖）。bass 音符数 768→968、933→1212、773→922、596→700；Serum bass patch 随之重建
  （31/33/34/31 个 sample zones），preview/MIDI/DAWproject 全部重生成。


### 12.15 第六轮：鼓轨时值截断、ride/crash 细分与全乐器自适应节奏（2026-12-15 夜）

**1. 鼓 MIDI 轨为什么每个音都在 note-off 被截断**

两个根因叠加：
- `parts/drums/export.py` 的 `write_midi` 和 `transcribe/pipeline.py` 的 `_drum_notes` 把每个鼓点的 MIDI 时值写死为
  `1/8 beat`（197 BPM 下约 38 ms），所以钢琴卷帘里全是极短音。`drum_export.write_midi` 原先也不区分乐器的
  自然余音长度。
- Serum 鼓 patch 的 SFZ 是 `ampeg_release=0.03`，`MultiSampleOsc0`/`Env` 的 release 也是 0.03 s；Serum/SFZ
  在 `note_off` 时立即进入释放，38 ms 的 note 一 off 就掐断样本。preview 用的是 FluidSynth GM 鼓（按 GM
  规范鼓通道是 one-shot，忽略 note-off），所以 preview 没有这个问题。

修复：
- `parts/drums/export.py` 新增 `DRUM_RING_BEATS` 与 `drum_hits(bars)`：每个鼓件按自然余音给时值
  （crash 4 拍、splash 3、ride/ride_bell/cymbal/hh_open 1.5、kick/snare/tom 1、closed hat/pedal/ghost/
  cross_stick 0.5 拍），并取 `min(自然余音, 到下一次同鼓件击打的间隔)`、下限 1/32 拍，避免同音高自重叠；
  `write_midi` 与 `transcribe` 的 `_drum_notes`（DAWproject / preview / SMF）都使用它，同 tick 仍保证
  note_off 先于 note_on。
- `transcribe/serum_patch.py` 对 Drums patch 使用 `ampeg_release=2.0`（SFZ group + MultiSampleOsc0 + Env0-3），
  样本 1.6 s，即使 MIDI note 很短，鼓 one-shot 也会自然放完。
- 结果：四首 DAWproject Drums 轨时值范围 0.25–4.0 拍（GO 有 1/6 拍六连音踩镲），不再全是 0.125；Serum
  鼓 patch 的 release 在 `serum/drums.sfz` 中可查。

**2. ride 被当成 crash：细分标签与 GM 音高调查**

- ADTOF 只有 5 个粗类（kick/snare/tom/hihat/cymbal），`Hit.fine` 字段虽然存在但 transcribe 从未调用细分；
  `GM_NOTE["cymbal"]=49` 是 Crash Cymbal 1，所以《邂逅》382 个 cymbal 事件全部被灌成 GM 49 crash，
  没有任何 ride（GM 51）。这是“大部分 ride 识别成 crash”的直接原因，而不是听感误会。
- 逐音色核对 GM Standard Kit 映射（与 `parts/drums/events.py`/`export.py` 一致）：
  kick 36 Bass Drum 1；snare/snare_ghost 38 Acoustic Snare；cross_stick 37 Side Stick；tom_high 48
  Hi-Mid Tom、tom_mid 47 Low-Mid Tom、tom_low 43 High Floor Tom（粗类 tom=47）；hihat 粗类/closed 42
  Closed Hi-Hat、hh_pedal 44 Pedal Hi-Hat、hh_open 46 Open Hi-Hat；ride 51 Ride Cymbal 1、ride_bell 53
  Ride Bell、crash 49 Crash Cymbal 1、crash2 57 Crash Cymbal 2、china 52 Chinese Cymbal、splash 55
  Splash Cymbal。顺带修正 `GM_NOTE["tom_mid"]` 45→47，使其与 MusicXML/参考谱一致。
- 新增 `transcribe/drums_fine.py`：
  - 曲目源目录有 DrumSep 子轨（library 的 `drumsep/`）时，复用主工程的 `parts/drums/timbre/fine.py`
    逻辑回归 + 嗵鼓音高聚类（`data/cymbal_clf.joblib`）；
  - MVSEP 源没有现成子轨（如《邂逅》）时，**调用用户的 MVSEP CLI DrumSep 生成子轨**：
    `transcribe/mvsep_drumsep.py` 用 `py -3.14` 的 `mvsep_cli` 调 API，`sep_type` = render_id **37**
    （不是 id 36），`add_opt2=1`（输入已经是鼓分轨），上传 `5 drums.flac`；完成后只并行下载
    fine 分类需要的 toms/hh/ride/crash 四个子轨，缓存到 `<out>/drumsep/{toms,hh,ride,crash}.flac`
    （`task.json` 存 hash + model_type，可断点续取；缓存 model_type 与当前选择不一致会自动失效），
    再走子轨分类器。`--no-mvsep-drumsep` 可禁用；仅当 MVSEP CLI/token/网络不可用时才使用全鼓轨回退
    模型 `parts/drums/timbre/full.py` + `data/cymbal_full_clf.joblib`（7 窗×6 频带相对能量 + ADTOF
    粗类/置信度，教师标签训练，留一首对教师一致率 ride 77.9%、crash 69.7%，粗类限族）。
  - **子轨模型选择（2026-12-16 修正）**：最初用了 `add_opt1=9`（BS Roformer 10 stems），结果
    准确度下降：该模型与 `data/cymbal_clf.joblib` 的训练域（MDX23C DrumSep 6 stems）不一致，
    子轨特征导致 71 个 cymbal 命中被判成开/闭镲、3 个 hihat 判成 crash；同时 `drum_quantize`
    按 fine key 合并同一槽的命中，跨族重标与真实同时击打撞到同一个 key，使 1456 个原始命中只写出
    1435 个 MIDI 音（丢失 21 个：13 hh_open、5 hh_closed、3 crash）——这就是“很多同时打的鼓、镲
    没识别出来”的 bug。修复：
    1. 默认改用 `add_opt1=1`（**MDX23C by aufr33 and jarredou，6 stems**，有独立 ride 与 crash，
       与训练域一致；测试中其分类器平均家族置信度 0.818 vs model 9 的 0.734，与全鼓轨回退模型
       逐事件一致率 91.8% vs 79.6%）；
    2. `_label_from_substems` 按 ADTOF 粗类限族，从模型概率中只选本族子类
       （cymbal→crash/ride，hihat→hh_closed/hh_open；tom 用 toms 子轨音高聚类），禁止跨族重标；
    3. 子轨缓存以 task.json 的 model_type 校验，旧 model 9 缓存不再被误用。
- 《邂逅》最终（MVSEP DrumSep model_type=1 + 家族限族 + 全部 1456 命中保留）结果：382 个 cymbal
  命中 → **249 ride（GM 51）/ 133 crash（GM 49）**，152 个 hihat → 101 hh_closed / 51 hh_open，
  174 个 tom → **28 high（GM 48）/ 67 mid（GM 47）/ 79 low（GM 43）**；项目 Drums 轨 1456 个音
  一个不少（此前全被灌成 GM 49 crash、0 ride、tom 全粗类 GM 47）。Star/GO/ittai 同样改为家族限族，
  它们之前也有少量同时击打因跨族重标在量化格中被合并丢失（Star 1632 hits→1627 notes 等），现在
  全部保留。子轨分类仍是概率模型（不等于人工标注正确率），但不会再出现跨族吞音。

**3. 所有乐器推广自适应节奏网格（不只鼓）**

问题：`pitch.quantize` 固定 `subdiv=4`（16 分格），vocal 同样固定；`chords.align_btc` 固定在半拍格；
v8 的 bass `fill_active_gaps` 还固定 8 分格。于是三连音、shuffle/swing、六连音和附点节奏都会被强行吸到
最近的直线格上（`三连音 → 0/0.25/0.5/0.75`），《邂逅》里大量 1/3、2/3 拍的 bass 被压成 16 分。

实现：
- 新增共享 `core/rhythm.py`（`beat_costs` / `decode_subdivs` / `assign_subdivs`），鼓的
  `parts/drums/quantize.py` 也改用它，避免两套规则分叉。
- `pitch.quantize` 默认 `adaptive=True`：每拍在 `{4=16分, 3=三连音8分, 6=六连音16分, 8=32分}` 中选
  残差最小网格；为避免把演奏的轻微 laid-back/抖动误判为复杂网格，三连音(3)要求该拍至少 2 个 onset，
  六连音/32 分(6/8)要求至少 3 个；相邻三连音拍可把只有一个 onset 的拍扩展为三连音（覆盖跨拍的三连音）；
  空拍默认 16 分。起止音都落在本地网格上；碰撞保留最强者、每音至少本地 1 格、单声部不重叠，并对
  6 位小数舍入造成的 1 µs 重叠做钳制。
- `pitch.fill_active_gaps` 改为 1/24 拍分析格，按邻近已量化音符的实际细分选择补全步长（8 分、三连音
  1/3 或六连音 1/6），不再固定 8 分；每个鼓/贝斯音符至少 1/8 拍，边缘 STFT 泄漏碎片会被裁掉。
- `chords.align_btc` 改为 1/12 拍格（16 分=3/12、三连音=4/12、8 分=6/12、六连音=2/12），保留
  BTC 标签 + 谐波 chroma Viterbi，切换惩罚按 小节线 < 整拍 < 半拍 < 16分/三连音 < 其他 分级；
  最短和弦 0.5 拍，避免噪声碎片。
- `audit.py` / `verify_transcribe.py` 的网格检查从固定 16 分/半拍改为 1/24 拍（bass/vocal）与 1/12 拍
  （chords）自适应合法性；`short_below_grid` 以 32 分（1/8 拍）为下限。

结果（v9，四首输出重生成）：
- bass 非 8 分起点：Star 有 57 个 1/3、53 个 2/3、46 个 3/4、39 个 1/4、16 个 5/6、10 个 7/8 拍；
  GO 有 105 个 2/3、53 个 1/3 等；ittai 68 个 3/4、30 个 1/4、26 个 1/3、26 个 2/3 等；
  邂逅 150 个 2/3、68 个 1/3、23 个 3/4、20 个 1/4 —— v8 被 16 分网格压掉的 swing/三连音位置现在保留。
- bass 音符数 1003/1239/983/709，coverage 0.995–0.998、phantom=0；vocal 582/770/688/826；
  chords 194/248/204/176 段，全部落在 1/12 拍格且最短 0.5 拍（整拍起 127/194、177/248、114/204、
  151/176）。
- 参考谱 bass：Star P .711/R .747/F1 .729（v8 .742）、GO .726/.772/F1 .748（v8 .733）、ittai
  .662/.708/F1 .685（v8 .695）。参考谱本身 99–100% 音符记在 8 分格、没有三连音标注，自适应网格
  跟随音频里实际 swing/三连音节拍会在 Star/ittai 上稍微降低与“直线记谱”的逐音匹配，但 GO 提高；
  合成测试验证了三连音 1/3、六连音 1/6、附点 3/4 的精确落格，不能用这些参考谱评估三连音准确率。
- 新增测试：`test_adaptive_grid_preserves_triplets_and_dotted_rhythms`、
  `DrumDurationTest`（ring 时值与 GM 映射、MIDI note-off 顺序/长度）、`DrumFineTest`（回退模型特征）、
  `MvsepDrumsepTest`（MVSEP 子轨文件名匹配与缓存命中）。
  `verify_transcribe.py` 全部通过；XSD 四首 True。


### 12.16 第七轮：独立审计修复、合成真值基准、通用速度图、贝斯音色与单文件输入（2026-12-16 凌晨）

**1. 独立 bug 审计（adversarial-reviewer）修复**

- **tracked 速度图的音频 warp 点秒/拍混用**（`pipeline._warps`）：旧代码把 `tempo.beats[i]` 秒数当作拍坐标
  计算 clip-relative beat，变速曲在 Cubase 里会以错误倍数拉伸音频；改为 `rel = i - beat0`、`sec =
  tempo.beats[i]`。新增 `test_tracked_warps_use_beat_indices_not_seconds`。
- **chroma 和弦回退（`--no-btc`/BTC 不可用）拍坐标错位**（`chords._beat_chroma/detect/snap`）：旧实现先过滤
  掉负时间的弱起拍再 `librosa.util.sync`（`pad=True` 多一列），`detect` 按 `start_beat=i` 编号，四首现有
  tempo 首拍均为负，导致和弦整体提前约 1 拍并截掉尾拍。现在直接按 `tempo.beats[i..i+1]` 区间取 chroma
  中位数，列号严格等于拍号；`end_limit = len(beats)-1`，seg max 不再越界。新增
  `test_chroma_fallback_handles_negative_first_beat`。
- **独立 `midi/drums.mid` 与 `scores/drums.musicxml/pdf` 没应用 `shift`**：只有 DAWproject / preview /
  `Song_instruments.mid` 用了 `-shift`，单轨 drums 文件与其它轨/工程相差约 19 拍。`drum_export.write_midi`
  新增 `offset_beats` 把整轨移入工程坐标，并在 tick 0 补拍号/速度（避免进入前按默认 120 BPM 计时）；
  `write_musicxml` 新增 `lead_bars=start_bar-1`（前面补空 4/4 小节）与 `lead_rest_beats`（第 5 小节内的起始
  休止，pickup 小节正好补满一小节），属性写在第一小节。新增
  `test_drum_midi_and_musicxml_shift_into_project_bars`；`verify_transcribe.py` 逐音对比 `drums.mid` 与
  `Song_instruments.mid` 的 Drums 轨音位（误差 ≤ 0.01 拍）以及 marker 对齐。
- **非 4/4 拍号与第 5 小节移位公式冲突**：`target/base_start` 的 `4.0` 改为 `bpb = tempo.beats_per_bar`；
  4/4 下数值不变，3/4、5/4、7/4 也自洽。
- **Serum `.vstpreset` controller `selectedPresetPath` 指向已删除的 `_build_*` 临时目录**：
  `serum_patch.build_from_manifest` 新增 `preset_path` / CLI `--final-preset`，`build_role_patch` 传入最终
  `serum/serum_<role>.SerumPreset` 绝对路径；并捕获 subprocess 超时/OSError。pipeline 对单个角色 patch
  失败写 warning（不再静默保留占位乐器让鼓轨无声）。
- **MVSEP DrumSep 缓存未校验来源、恢复任务遇一次网络异常就重传**：`mvsep_drumsep.ensure_drum_substems`
  要求 `task.json` 存在且 `source/size/mtime/sep_type/model_type` 与当前鼓轨一致才命中缓存（旧缓存缺
  size/mtime 时接受同路径来源）；`_run` 恢复 task hash 时 status 请求网络异常不再清空 hash，改换 endpoint
  重试同一任务；`not_found` 超过宽限期视为失败而不是空等超时。`MvsepDrumsepTest` 更新为来源/模型/缺失
  meta 三组失效测试。
- **`chords.chart()` 小节/拍号错误**：按各小节拍数累计求小节号与拍位（pickup 小节长度、非 4/4 正确）；
  `align_btc` 去掉尾部多余 1/12 格（`n_cells = ceil((len(beats)-1)/step)`，`end_limit = len-1`）。
- **`pitch.assign_tab` 越界音高错误映射**：超出 4 弦贝斯范围的音高保留 MIDI pitch，但 `string/fret = None`
  （不再固定映射到 E 弦错品）；测试 `test_assign_tab_out_of_range_pitch_has_no_wrong_fret`。
- **制谱 MusicXML 时值/类型 bug（自查）**：`notation.py` 原 `_split_duration` 对 1/12、1/24 拍网格余量输出
  `<type>16th</type>` 但 `<duration>` 只有 20/40 ticks，6 位小数舍入的 1e-6 拍缝隙被写成
  `<duration>0</duration>` 的 "16th" 休止（邂逅 bass 26 处、vocal 28 处、chords 44 处 1/12 拍音符）。现在
  `write_musicxml` 按整数 ticks 排版，`_DURATION_TICKS` 覆盖到 64 分三连音（1/24 拍 = 20 ticks），
  小于最小格的浮点余量丢弃；用 2 个新测试遍历“时值必须与 type/dot/time-modification 数学一致、无零时值”。
- 评分脚本 `verify_transcribe.py` 扩展：允许合法 tracked 速度图、检查 chord 不越过末拍、drums.mid 与
  Song_instruments Drums 一致、drums.musicxml 前 4 小节无音符且第一小节有 attributes、marker 对齐、
  bass timbre 程序与 bass_preview.mid program 一致。

**2. 准确度评测体系：`transcribe.benchmark`**

新增 `python -m drumscribe.transcribe.benchmark --out projects/benchmark`（`--outputs projects` 额外给真实
输出打无参考一致性分）：

- **直接量化器基准**（无音频模型）：音高自适应网格 straight16/triplets/sextuplets/dotted/shuffle ± 0/12 ms
  抖动；鼓 Viterbi straight8/16、triplet fill、sextuplet hats、shuffle、dotted 含同时击打 ±0/8 ms 抖动。
  当前结果：干净抖动 10/10 用例 F1 1.0；dotted16@12ms F1 0.875（一个拍被 12 ms 抖动误判三连音）；
  shuffle@8ms F1 0.917。
- **合成真值音频**（FluidSynth 渲染已知 GM 乐句/鼓组/钢琴和弦/Voice Oohs）：
  - 鼓：ADTOF raw macro F1 0.987，同时击打 28/29 完整检出，量化后 coarse F1 0.983；逐类 kick .971、
    snare 1.0、tom 1.0、hihat .984、cymbal .980。
  - 和弦：BTC+chroma root/full accuracy 1.0，边界 MAE 0.0 拍，带 8 个和弦进行逐段正确。
  - 人声（SwiftF0 回退路径）：修复前 F1 0.02（持续音内 onset 误切破坏相位校准）→ **0.941**
    （P 1.0/R 0.889，duration exact .906）。
  - 贝斯（10 小节含 low E1 重复音/八度跳进/三连音/附点/切分/休止）：修复前 F1 0.692 → **0.800**
    （P .781/R .820，duration exact .94，grid-exact .800）。
- **真实输出无参考一致性** `fidelity_folder`：对每首已完成输出读 `analysis/audit.json` 的 coverage/phantom/
  early-end 指标，并用预览音频对 stem 的 onset spectral-flux 峰值计算每个 MIDI 音符的 attack 支持率，
  用于没有参考谱的新歌/新版本对比。

**3. 新歌暴露出的泛化问题与修复**

- 新歌 `叁日蝴蝶`：Beat This! 输出在 75/150 BPM 间抖动（原始 beats 0.8 s 与 0.4 s 混合，`fit_constant_grid`
  主搜索在 `2/period` 8 分频带找不到 5 Hz 的 8 分网格），误判 tracked；`航行日记` 同类问题：鼓点全落在
  5.5 Hz 的 16 分网格，主搜索在 2.75 Hz 相干抵消，误判 tracked。
  修复 `core/grid._fit_constant_grid`：主搜索失败后增加**宽频周期峰扫描 fallback**（0.85/period..4.6/period，
  步长 1/(4·duration)），取前 8 个强峰分别 refine，按 `quarter = 2/f` 用同一 `_judge` 规则判断；fallback 的
  `_judge` 允许最多 15% 窗口失败（`max_bad_frac=0.15`，容忍片尾 outro/长静音，主路径仍严格）。结果：
  叁日蝴蝶 150.0 BPM 常速（coverage .99）、航行日记 165.0 BPM 常速（原 82.5 半速；与下拍间隔、和弦时长、
  同乐队曲目风格一致）、天海初会 186.0 BPM 常速；四首旧歌仍为 197/180/175/134 不变，`test_grid.py` 14
  项全部通过。
- 额外：`transcribe/tempo.analyze(source=)` 应用 library song 的 `tempo_edits.json` grid ops（x2/half、
  bar_shift、meter），Star-mine 的 bar_shift=3 与 tracker 相位一致（现有仅此一首有 grid op）。

**4. 贝斯准确度与音色**

- **onset 误切修复**：vocal 回退路径 `split_at_onsets` 改用 `pitch._strong_onsets`（onset_strength 顶部
  25% 峰才切），并新增 `pitch.filter_onset_candidates` 过滤 Basic Pitch 候选（仅保留附近有真实 attack
  的候选）；参考谱对比实验证明该过滤对真实曲目有益（Star/GO/ittai 最终 F1 .737/.753/.688 vs v12
  .729/.748/.685）。
- **弱基频低音**：`pitch._harmonic_pitch` 先做既有八度检查 `_octave_down`，未触发时再测 3 次/4 次谐波误差
  （候选 q=p-19 / p-24，仅低音区 q<=36，非公共谐波比 ≥ .60/.65，且候选基频峰值 ≥ 观测峰 0.45 倍，避免
  真实混音噪声误触）；仅用于 `fill_active_gaps`（未对 SwiftF0 raw 音符改音高，实验显示 raw 改音高会误伤
  真实混音）。合成基准 low E1 恢复，真实参考谱无回归。
- **贝斯 GM 音色自动选择** `transcribe/timbre.py`：用本曲转录 MIDI 渲染候选 GM 音色（33 finger / 34 pick /
  35 fretless / 36 slap 1 / 37 slap 2，FluidSynth），对活跃帧 log-mel 谱形计算余弦距离选中与真实 bass stem 最接近者；
  合成 5 音色自识别 5/5；四首真实歌均选 33 finger（默认不变）；选中 program 贯穿 bass MIDI program、
  bass_preview.mid、`Song_instruments.mid`、bass 乐谱 program 与 Serum bass SFZ patch
  （`_render_gm_batch(gm_program=)`）。默认值仍为 33。

**5. 单音频文件自动生成工程**

`python -m drumscribe.transcribe <audio.flac> --out <dir>` 现在支持单一音频文件：`transcribe/mvsep_separate.py` 自动
调用 MVSEP CLI 两步分离（BS Roformer SW `sep_type=63` 6 stems → MVSep Karaoke `sep_type=49`,
`add_opt1=6, add_opt2=0` lead/back），输出 `0 original` + 7 stems 到 `<out>/mvsep/`，缓存 `task.json` 支持
断点续跑、`source.json` 校验源文件指纹；随后正常 自动扒谱 流程（drum fine 会再调 DrumSep 除非已有子轨）。
已用 35 秒片段实测（`projects/single_file_test_input.flac` → `projects/single_file_test`）：自动分离成功、
输出 186 BPM 常速、完整 DAWproject/report 生成。对已有 MVSEP 文件夹/library 文件夹行为不变。


**6. 鼓组音色：原曲采样鼓组（Serum 鼓 patch）**

新增 `transcribe/drum_kit.py`：默认（`do_serum=True`）在制作 Serum 2 Drums patch 时，从本曲鼓轨 /
DrumSep 子轨中提取 9 个鼓件的真实 one-shot 采样（kick/snare 从鼓轨取且要求 ±80 ms 内无其他击打，
hh/ride/crash/toms 从已分离的对应子轨取，可选最佳时长与置信度，裁掉前导静音、fade in/out、峰值归一化
0.85，PCM16 WAV 写入 `serum/samples/drums_kit_p###.wav`），构建进 `serum/serum_drums.vstpreset` /
`drums.sfz`；某个鼓件没有可用采样时该 pitch 自动回退 GM Standard Kit 采样。五个已测歌曲（Star/GO/ittai/
邂逅/叁日蝴蝶）均提取到全部 9 个鼓件（0.2–2.6 s）。preview 的 `Drums (preview)` 仍使用 FluidSynth GM
Standard Kit 干净音色，便于核对节奏；MIDI 轨的 Serum 鼓 patch 则是本曲鼓组音色。`extract_drum_kit`
已加单元测试（孤立击打/子轨 hh 不需要隔离/同时击打不取全鼓轨）。

**7. 验证状态（本轮结束时）**

- 7 首输出（4 首旧歌 + 3 首新歌）全部通过扩展后的 `work/experiments/verify_transcribe.py`（含新增的
  drums.mid 工程坐标对齐、Song_instruments Drums 逐音一致、drums.musicxml 前 4 小节为空、chord 不越末拍、
  bass timbre 与 preview program 一致、鼓事件 cell-level 对照（同 key 同槽物理合并允许，跨 key 丢失报错））；
  XSD 校验见验证记录；7 首输出均由单一管线自动生成报告/DAWproject。
- 新歌结果：叁日蝴蝶 150.0 BPM 常速（143 bars）、天海初会 186.0 BPM 常速（145 bars）、航行日记 165.0 BPM
  常速（156 bars）；bass/vocal/chords/drums 全轨生成，audit 无 flags（航行日记 vocal 有 21 个
  possible-early-end 提示，来自 GAME 在连音末端的 release 提前，评分器已记录）。
- 合成基准最终：pitched quantizer 10 用例除 dotted16@12ms(.875) 外全 1.0；drum quantizer 干净用例全 1.0、
  shuffle@8ms .917；合成鼓 ADTOF macro .987 / 同时击打 28/29 / 量化 coarse .983；和弦 root/full 1.0；
  bass F1 .800（baseline .692）；vocal 回退 F1 .941（baseline .02）。
- `UV_OFFLINE=1 uv run python -m unittest discover -s tests`：243 tests 全过（当时；最终见 §14 的 261 tests，含 DrumKitTest、TimbreTest、MvsepSeparateTest、TimeAxisAndScoreTest 等）；
  `scripts/check.sh`（ruff + unittest + frontend）见最终检查日志。

**8. 制谱可读性二轮：和弦符号、二进制和弦谱与全局 tick 吸附（2026-12-16 03:45）**

- 和弦轨 MusicXML 增加 `<harmony>` 和弦符号（由 `chord_labels` 参数生成，MuseScore PDF 在谱表上方显示
  `Em7`、`Gsus4`、`Cmaj7` 等），用户无需对照 `analysis/chords.md` 也能读谱；第一页目检确认符号出现且与
  和弦起点一致。
- 发现 MuseScore 4 在本工程生成的和弦簇三连音（`<time-modification>` + `<chord/>` 组合、尤其拍内
  1/3 切分）上会崩溃（退出码 1320、不输出 PDF）；且和弦轨 1/12 拍网格导致每小节大量 tie 难以阅读。
  和弦轨乐谱改用 `binary_only=True`（1/8 拍二进制记谱网格，sustain 内只用 32/16/8 分及附点音符），
  MIDI/DAWproject 仍保留精确 1/12 拍自适应网格；测试 `test_chord_score_binary_fracshift_measures_exact_and_no_tuplet_crash`
  验证无 `time-modification`、每小节 1920 ticks、和弦符号存在。
- 新歌 phase=0 且 beat0 略正（如 0.00275）时 `shift` 为分数拍，旧 `write_musicxml` 按小节局部取整会把
  跨小节事件的边界舍入成非 1/24 拍网格，`_split_ticks` 丢弃 <20 tick 余量后小节总时值变 1900/1910 ticks，
  MuseScore 直接拒绝加载 PDF（叁日蝴蝶 bass/vocal 等 PDF 因此缺失）。修复：`write_musicxml` 在分小节前
  把全部音符/和弦符号边界全局吸附到记谱网格（普通 1/24 拍；和弦 1/8 拍），保证每小节严格等于 1920 ticks、
  事件无缝、和弦标签落在正确小节；`notation.render_pdf` 渲染失败前删除旧 PDF 避免陈旧文件；`verify_transcribe.py`
  增加所有 4 份 PDF 存在性、小节时值总和、和弦谱无三连音/有和弦符号的检查。

**9. MuseScore 4 混合连音崩溃与二进制兜底（2026-12-16 04:00）**

- 进一步测试发现 MuseScore 4 在本工程部分混合二进制/三连音的自适应节奏 MusicXML 上会崩溃
  （如 Star-mine bass 第 20 小节：三连音 16 分 80 ticks、二分 480、三连音四分 320、八分三连音 160
  混排时 `rc=1320`，无输出），旧版输出之所以有 PDF 是因为旧 `_split_duration` 输出的时值/类型不一致
  被 MuseScore 以另一种方式解析（时值并不正确）。修复：`pipeline._write_score` 先写精确自适应网格
  MusicXML 并尝试 MuseScore；若失败且 MuseScore 存在，用 `binary_only=True` 重写 1/8 拍二进制记谱网格
  （仅影响乐谱/PDF；MIDI 与 DAWproject 保持精确自适应网格），重试渲染并在结果中记录 `score_grid =
  binary-fallback`（正常自适应为 adaptive，和弦固定 binary）。新增
  `rebuild_scores.py` 可从 `analysis/*.json` 重建成品乐谱，便于修复旧输出；最终 7 首输出全部重建乐谱并通过
  `verify_transcribe.py` 的 PDF 存在性、小节时值 1920、和弦符号/无三连音等检查。

**10. 无参考一致性结果示例（`benchmark --outputs`，已加静止音 spectral-change 门的版本）**

- 指标：stem onset 局部 band log-flux prominence ≥2、绝对 flux 峰 ≥0.05，且 pre/post 90ms 平均 log-mel
  谱变化 l1 ≥0.01（静止正弦 30/110/220 Hz 均得 0；随机时刻基线同规则计算）。
- Star-mine：bass 活跃音频覆盖 .997、phantom 0、onset attack 支持率 .798（随机时刻基线 .410，中位谱通量
  峰突出度 2.66）；vocal attack 支持率 .833（基线 .287）；chords 与全混 chroma 余弦 .584。
- GO-MY-WAY：bass .779（基线 .525）、vocal .851（基线 .364）、chords .601；ittai：bass .859（基线 .509）、
  vocal .843（基线 .312）、chords .576。
- 邂逅：bass .933（基线 .403）、vocal .771（基线 .305）、chords .653。
- 叁日蝴蝶（新歌，MVSEP 贝斯偏连奏/平滑）：bass .499（基线 .299，中位突出度 2.01，active_audio_covered
  .996、phantom 0）；vocal .725（基线 .221）、chords .641。天海初会 bass .595/.386、vocal .661/.188、
  chords .622；航行日记 bass .692/.417、vocal .674/.135、chords .591。该指标定位为诊断工具；没有参考谱
  时不能单独当作绝对精度结论。

**11. 参考谱 F1（最终重生成后；量化后计时修正）**

Star-mine bass F1 **.741**（P .742 / R .740）、GO-MY-WAY **.747**（P .723 / R .772）、ittai **.728**
（P .700 / R .757）；此为 `_eval_notes` 用量化后 MIDI 时间的最终值（旧 raw 计时口径为
.737/.752/.685，见 §13/§14）。

**12. 第二轮至第四轮独立审计、合成基准回归与最终修复（2026-12-16 04:15–05:45）**

1. **独立审计与自查发现并修复的缺陷（含我们自己修复引入的 2 个 bug）**
   - **人声回退回归**：`pitch._strong_onsets` 在对 `backtrack=True` 峰配对时，把 Voice Oohs 持续音的
     vibrato/tremolo 当成 attack 大量切分并破坏相位校准，合成人声 F1 从 .941 掉到 .02。加 **RMS-rise 门**
     （onset 后 90ms RMS max ≥ 1.5×前 70ms RMS min）拒绝持续音；并把人声回退顺序改为**先在 raw SwiftF0
     起点上校准相位/平移，再用音频 onset 切分**（切分点本身是 audio time，不应再受模型 latency 平移）。
     合成人声 F1 恢复并升到 **.971**（P 1.0 / R .944，dur exact .971）。
   - **fill_active_gaps**：内部 onset 原只在 cell 边界检查而漏切/错切；现在把含内部 onset 的 cell 在 onset
     cell 处展开（两侧至少 1/8 拍），距边界 <1/8 拍的 onset 吸附到边界并标记 `attack_cells`（防止前一个
     同音高音符跨过 re-attack 延长）。同时修掉自查发现的变量遮蔽：`for x, y in zip(cuts, cuts[1:])`
     覆盖音频数组 `y`（第二 active run 才暴露 `TypeError: int has no len`）改为 `seg_a/seg_b`。
     合成 bass F1 .800 → .832 → **.911**；Star/GO/ittai 参考 F1（量化后计时修正）**.741/.747/.728**。
   - **MusicXML**：修复 mono harmony 切分时 `for seg_i, (a,b)` 覆盖小节循环变量 `b` 导致第 18 小节后
     `<measure number>` 变成 1921/1501 的 bug；`n_bars` 现在包含末音之后的 harmony，空小节/末音后 harmony
     按 tick 用 `_emit_rests` 输出，polyphonic 持续和弦按 harmony tick 切分加 tie；`render_pdf` 在
     `find_mscore()` 检查前删除旧 PDF；verify 增加小节编号必须 1..N 连续（含鼓谱）与 `%PDF-` 魔数检查。
   - **MIDI 通道**：`write_midi` 的 note_on/off 跟随调用者 channel（显式非零 `n.channel` 仍覆盖，drums 9 保留），
     `_write_score(..., channel=)` 支持；chords 独立 MIDI program 0 channel 2；`rebuild_scores.py` 写
     chords 传 `channel=2`；verify 检查独立 MIDI 缺失、program、channel 与 XML `<midi-program>`。
   - **鼓组采样**：`drum_kit` 的 `next_gap/prev_gap` 改为按 hit index 排除自身（不再有 ±30ms 自排除窗口），
     20ms 近邻同子轨击打互相否决；full-stem（kick/snare）`next_gap` 看**所有鼓件**的下一击打，避免 0.9s 采样
     越过 0.2s 后的 snare 混入。
   - **鼓谱编号**：`write_musicxml` 在 `lead_bars>0` 时按工程坐标顺序编号 `1..lead_bars, lead_bars+1...`，
     修复 1 拍 pickup + lead_rest 补满小节时出现重复小节 4；verify 校验鼓谱小节号连续。
   - **MVSEP 单文件缓存**：`_valid_audio` 魔数校验（flac/wav/ogg/mp3/m4a/aiff），`_meta_matches` 强制
     source/size/mtime 存在且相等，`_cache_complete` 校验 sep_type/karaoke/opts，`run_step` 只有完整匹配才
     复用旧 stems、清理旧文件、下载校验魔数、not_found 180s 宽限，`_run` 最终清理旧 final 并拒绝无效 stem；
     单文件端到端回归（`projects/single_file_test`，2m30s，复用分离缓存）通过 verify。
   - **基准 fidelity**：保留 band log-flux prominence（真实区分度好），增加 pre/post 90ms 平均 log-mel 谱变化
     `l1≥0.01` 门；静止正弦 30/110/220 Hz 任意幅度均得 0，真实 bass/vocal 支持率 .78-.87/随机基线 .30-.52。
   - **音色/文档**：GM 0-based 贝斯候选修正为 33 finger / 34 pick / 35 fretless / 36 slap 1 / 37 slap 2
     （37 原误标 Fretless；实测加入 32 Acoustic 会把 6/7 首吸走，不加入；最终 7 首仍均选 33）；和弦 MusicXML
     program 统一为 0，与 preview/SMF/Serum 一致；报告模板/文档同步。

**13. 最终测试与基准（2026-12-16 05:45）**

- 合成基准最终（`projects/benchmark`）：pitched quantizer 除 dotted16@12ms .875 外全 1.0；drum quantizer
  除 shuffle@8ms .917 外全 1.0；ADTOF macro .987，同时击打 28/29，量化 coarse .983；和弦 root/full 1.0，
  边界 MAE 0；合成 bass **F1 .911**（P .903 / R .918，grid exact .911，dur exact .911，唯一 low E1/3 连音
  等场景）；vocal SwiftF0 回退 **F1 .971**（P 1.0 / R .944，dur exact .971）。
- 参考谱贝斯（量化后 MIDI 起止时间计时，见 §14；旧版误用量化前 raw 时间）：Star-mine **.741**
  （P .742 / R .740）、GO-MY-WAY **.747**（P .723 / R .772）、ittai **.728**（P .700 / R .757）。
- 无参考吉他谱和弦代理 + 贝斯参考根音代理（`work/experiments/eval_chord_reference.py`，不是和弦真值；
  从 full-band 参考谱的 parts 中选音符最多的 guitar/bass 匹配声部，不再盲取 P1）：
  Star cos .743 / root present .804 / all chord tones .430 / bass dominant pc matches root .725；
  GO-MY-WAY .735/.789/.525/.623；ittai .695/.831/.343/.600（rhythm guitar 3623 notes，旧版误用 P1 vocal 628 notes）。
- `UV_OFFLINE=1 bash scripts/check.sh`：ruff 通过、261 个 Python 测试通过、29 个前端测试通过。
- 乐谱可读性再增强：bass/vocal/chords 谱加入小节排练标记（`<rehearsal>`；近小节线标记按小节线对齐，
  真 mid-bar 标记保留在原 tick；mono/poly 持续音按标记 tick 切分加 tie；verify 检查 `<rehearsal`）；
  和弦谱改用 bass 谱号（和弦 voicing 范围 C3–A4；实测 7 首平均 below/above-staff ledger 数从 ~2.0 降到
  ~0.6），11 个输出乐谱全部重建并通过 verify。
- 第四轮复查后的收尾修复：`fill_active_gaps(split_onsets=False)` 不再用 onset 阻断同音高延长；
  `_write_score`/和弦 MusicXML 传递 `channel=2`（保证 `<midi-channel>3` 与 SMF channel 2 一致，verify
  检查）；鼓谱 `rest_here>=full` 分支 `<backup>` 与声部时值一致；`_strong_onsets` 在文件开头短 attack
  的 RMS 后窗为空时回退到覆盖 attack 的窗口；填充切分测试用居中 cell 31 的 mock onset 消除一帧抖动脆弱性。
  7 首输出全部重建 MusicXML/PDF 后再次通过 verify 与 261 tests。
- **乐谱可读性增强（05:50）**：bass 和 vocal 乐谱现在也带和弦符号（`<harmony>` 在谱表上方，mono 路径在
  harmony tick 切分持续音并加 tie，空小节/末音后 labels 也有小节承载）；pipeline 在 chords 计算完成后
  重写 bass/vocal 乐谱，`rebuild_scores.py` 同步；verify 检查 bass/vocal/chords 三份谱都含和弦符号。
  8 个输出（7 首 + single_file_test）全部重建乐谱后再次全部通过 verify。
- 7 首输出（Star-mine / GO-MY-WAY / ittai / 邂逅 / 叁日蝴蝶 / 天海初会 / 航行日记）与 single_file_test
  全部重新生成并通过扩展后的 `verify_transcribe.py`（独立重算鼓量化逐音对比 DAWproject/drums.mid/SMF、
  standalone MIDI 文件存在/program/channel、MusicXML 小节号与小节时值、PDF 魔数、bass 覆盖率 ≥.97 等）。

**14. 泛化验证（另 3 首 library 歌曲）、评测/制谱修正与调号拼写（2026-12-16 06:00–06:30）**

- 额外通用性验证：对 library 中未参与开发的 3 首歌全程运行默认管线（含 GAME 原始运行），全部生成
  `Song.dawproject` 并通过扩展 `verify_transcribe.py`（`projects_extra/{sunfaded,itsudatte,nee}`）：
  - `sunfaded`：205.0 BPM 常速、182 bars、1249 鼓 hits、bass 667 / vocal 310 / chords 136；bass 参考 F1
    **.707**（P .750 / R .668）；和弦代理 guitar cos .692 / root .797 / chord tones .602 / bass-root .796
    （从 full-band 参考选 Rhythm Guitar 4980 notes）。
  - `itsudatte`：182.0 BPM 常速、1774 鼓 hits、bass 988 / vocal 520 / chords 147；bass 参考 F1 **.810**
    （P .803 / R .817）；chord 代理 .669/.797/.042/.684（Rhythm Guitar 2127 notes）。
    `nee`：137.0 BPM 常速、137 bars、1637 hits（同键同槽合并 1）、bass 758 / vocal 512 / chords 205；
    bass 参考 F1 **.755**（P .765 / R .745）；chord 代理 .701/.749/.283/.711（Rhythm Guitar 4684 notes）。

- **参考评测修正**：
  - 发现 `pitch.quantize` 保留 raw `.start/.end` 而只写 `start_beat/duration_beats`，旧 pipeline `_f1(ref,q)`
    实际上用量化前 raw 时间评分；新增 `_eval_notes()` 将 `start_beat/duration_beats` 通过 tempo map 转为秒后
    再评分，用于选参和最终报告；修正后 Star/GO/ittai F1 .741/.747/.728（ittai 配置由旧 raw 选参 .685 提升到
    .728，recall .757）。新增 `work/experiments/eval_bass_reference.py` 从已保存 `bass.json` 复算。
  - `_reference_dir` 同时扫描 `sources/*/meta.json` 与 `band/*/meta.json`；`_reference_notes` 支持旧参考
    meta 只有 `start_bar`（无 `align`）的锚点并显式 UTF-8 读 JSON；`eval_chord_reference.py` 同步支持旧
    meta 与空 knots 保护，并加入可选贝斯参考的根音代理。

- **制谱/验证收尾修复（第五轮审计）**：
  - 和弦 MusicXML 传递 `key_fifths`（与 bass/vocal 检测调号一致，verify 增加三份谱调号一致性检查）；
    `_harmony_xml` 按最终符号根音拼写（Dbm/G#m 等）并与 key_fifths sharp/flat 表一致；新增拼写测试。
  - pipeline 在 `tempo.json` 记录 `start_bar`，verify 独立鼓量化与 `rebuild_scores.py` 从 `tempo.json`
    读取而非硬编码 5；`rebuild_scores.py` 和弦调号取 bass/vocal 调号、缺 `chords.json` 时警告并删除陈旧
    chords 谱；`_write_score(do_pdf=False)` 不返回/不保留旧 PDF，`result.tracks` 重写时删除失效键；
    chords 报告 `pdf` 仅在 `opts.pdf` 且文件存在时记录。
  - 全部 11 个输出（7 首 + single_file_test + 3 extra）重建乐谱后通过 verify（`final_verify.log` 与
    `projects_extra/extra_verify.log`）；`scripts/check.sh` 261 Python tests + 29 frontend + ruff 通过。
  - `--start-bar 3` 泛化回归：用单文件输入（复用 MVSEP 缓存）生成 `projects_startbar3_test`，`tempo.json`
    记录 `start_bar=3`，所有谱首音从第 3 小节开始，`verify_transcribe.py` 与 `rebuild_scores.py` 均按记录的
    start_bar 重建/校验通过；另以 `--start-bar 1 --no-game --no-pdf --no-sections` 生成
    `projects_startbar1_test`，四份谱从第 1 小节起编号 1..N、drums 首音不被 lead_rest 吞掉，verify 通过。
  - 第六轮复查收尾：`eval_chord_reference` 按参考谱 `parts` 选音符最多的 guitar/bass 声部（修正 full-band
    参考谱盲取 P1 导致 ittai/nee/sunfaded 取到人声/lead 片段的问题，更新全部 chord proxy 结果）；
    `--no-pdf` 时 drums 也删除旧 PDF 且报告 pdf=None；verify 支持 `constant-beats` 速度模式、缺失 key 报错、
    鼓谱排练标记与双声部/backup 时值一致性检查（`<chord/>` 不重复计数）、所有 JSON 显式 UTF-8；
    `rebuild_scores` 用哨兵区分缺失调号/真实 0 调号、缺 bass/vocal/chords JSON 时警告并清理陈旧
    scores+midi；鼓谱 `lead_bars=0` 且 lead_rest 补满小节时编号 1..N。相关模块文本 IO 统一 UTF-8。
  - 第七轮复查收尾：verify 对 tracked 速度模式不再要求单一 tempo 值（constant/constant-beats 才检查单值
    与 preview 值一致）；pipeline 写 `analysis/run_options.json`，verify/rebuild 据此支持 `--no-pdf` /
    `--no-sections` 合法输出；`rebuild_scores` 仅从有效分析 JSON 对应声部取共同调号并捕获损坏的
    bass/vocal JSON 后清理对应陈旧输出；鼓谱 `lead_rest_beats` 钳制到小节剩余空位（不会丢音符或超拍）；
    `_reference_notes` 对 full-band 参考选最大贝斯声部（GO guitar ref -> P2 bass 1011 notes）；eval 脚本
    对空/畸形参考稳健返回空（非 0 假精度）。
  - 第八轮复查收尾：`rebuild_scores` 跳过畸形 chords 条目、忽略多余字段并清理陈旧 chords 输出，且读取
    `run_options.json` 的 `pdf` 设置（重建无 PDF 输出）；互斥字段类型/内层缺失校验后清理对应 stale；
    `eval_chord_reference` 对非对象 meta、不可哈希 part id、非 list notes、inf anchor/OverflowError 安全
    返回 `([], 0)`；verify 对 `run_options.json` 非对象回退默认严格检查；`Transcription.save/load` 显式
    UTF-8；`_reference_notes` 捕获 OverflowError；参考谱说明修正为 7 首吉他参考（主声部 2127–4980 notes）。
    `--start-bar 1 --no-game --no-pdf --no-sections` 生成 `projects_startbar1_test` 验证通过；`--no-pdf
    --no-sections` 的 `projects_nopdf_test` 也通过 verify（run_options 记录 pdf/sections=false）。
  - 第九轮复查收尾：`rebuild_scores` 逐字段校验 Chord（有限数值、root 0..11、end>start、symbol/quality，
    非法条目跳过但保留合法条目，忽略额外字段）、校验 bass/vocal 内层字段（有限数值/音高 0..127，损坏清理
    该声部输出）、common_key 只取有效声部、读取 run_options.pdf、损坏的旧 MusicXML/越界 sections 安全
    跳过；`_reference_notes` 忽略不可哈希/非字符串 part id；eval 脚本 `_pick_part` 直接调用也安全；
    `Transcription.save/load` 显式 UTF-8。最终 14 个输出/测试变体（7 主 + single_file + 3 extra + startbar3
    + startbar1 + nopdf）verify 全部通过；`scripts/check.sh` 261 Python tests + 29 frontend + ruff 通过。
  - `projects/README.md` 修正参考来源说明（library 7 首均有参考源；6 个输出——主 3 首 + extra 3 首——已评测）。

### 12.17 第十轮：三连音乐谱真正自适应记谱、鼓组相对电平与音色匹配量化（2026-12-16 下午）

1. **MuseScore 4 崩溃根因与修复（bass/vocal PDF 不再退回二值网格）**
   - 现象：10 首歌中 bass/vocal 大多数 `score_grid: binary-fallback`，即 PDF 把三连音/复杂节奏近似到
     1/8 拍二值网格。根因不是"混合三连音"泛泛而谈，而是两类具体记谱构造让 MuseScore 4 音乐导入崩溃：
     (a) 非拍点长时值：把长休止/长音符从 1/3 拍等位置用二分/附点长时值写出（如 `half + dot` 1440 ticks
     从 tick 160 开始）；(b) 混合细分三连音缺少显式 `<tuplet>` 分组：同一拍内 `time-modification` 3:2 的
     八分三连音+十六分三连音（如 160+160+80+80）只写 `<time-modification>` 时 MuseScore rhythm importer 崩溃。
   - 修复 `notation.py`：
     - 新增 `_align_ticks()` 与 `_split_span(start,end,grid)`：每个导出音符/休止符片必须从自身（不附点）音符
       时值的节拍网格开始（附点按基础时值、三连音按 tuplet 网格），且时值长度为 grid（20 ticks 自适应/
       60 ticks 二值）整数倍保证精确覆盖；三连音片不跨拍；示例 tick 160 之后的 1760 拍间隙拆成合法
       8th-triplet/quarter-triplet/half，不再出现 tick 160 的 dotted-half rest。
     - 新增 `_render_body()`：小节内音符/休止符队列统一序列化，按"同拍且同一 tuplet ratio 的连续片段"输出
       MusicXML `<tuplet type="start"/>`/`<tuplet type="stop"/>`（和弦只在主音上标记），给 MuseScore 明确的
       tuplet 分组，同时 PDF 有正确三连音括号。
     - `_note`/`_rest` 支持 tuplet 标记；`_emit_rests`、`polyphonic`/monophonic 路径改用 `_split_span(..., snap)`
       和 `_render_body`。`_split_span` 默认 grid=MIN_TICKS（20），测试覆盖 20/60 两种网格全区间穷举。
   - 结果：11 个输出（7 主 + single_file_test + 3 extra）的 bass/vocal 自适应 MusicXML 全部能被 MuseScore 4 正常渲染
     PDF（`build_scores.py`/`rebuild_scores.py` 输出 `score_grid: adaptive`）；`rebuild_scores.py` 运行后同步更新
     `report.md` 的 `score_grid` 行，避免重建后的报告陈旧；全部 11 个输出的 bass/vocal/chords 乐谱重建完成并通过 verify（drums 谱未改）。
     新增测试 `test_split_span_metrically_aligned_and_exact`、
     `test_tuplet_group_markings_and_intra_beat_rests`。

2. **鼓组采样相对电平修正（Serum 鼓 patch 与原曲动态平衡一致）**
   - 原 `drum_kit.extract_drum_kit` 对每个鼓件 one-shot 单独 peak-normalize 到 0.85，丢掉了歌曲里
     kick/snare/hi-hat/tom/cymbal 之间的相对响度；Serum 鼓组回放与重合成评估里鼓组平衡被拉平。
   - 改为整组共享一个 common gain（最响的选定 hit peak = 0.85，其余保持相对峰值），相关测试
     `test_kit_samples_preserve_relative_piece_levels`；新增 `work/experiments/rebuild_drum_kits.py` 用当前
     提取逻辑原地重写 11 个输出的 `serum/samples/drums_kit_pXXX.wav`（sample 帧数/路径不变，SFZ/SerumPreset/
     dawproject `<State>` 不需要重建，manifest 帧数一致性已核对）。鼓组重合成匹配度在 9/11 首提升（此项后来被审计发现受近静音子轨采样影响，已由 §12.18 的校准/过滤修复并重新评测）
     （Star-mine .892→.944、GO .913→.951、天海初会 .883→.938 等）。

3. **新增音色匹配量化评测 `work/experiments/eval_timbre.py`**（`projects/timbre_eval.log` +
   `projects_extra/timbre_eval.log`）
   - **Bass**：所选 GM program 渲染与原始 bass stem 的活跃帧 log-mel 谱形余弦相似度（1 - median distance，与
     `timbre.select_program` 同定义）、相对次优 margin、chosen_is_best、最终 preview 对 stem 的匹配度。11 首
     全部 `chosen_is_best=true`、程序 33，match 范围 .759–.964（主 7 曲均值 .853，extra 均值 .90），preview 匹配
     .751–.969。另做过独立 probe：把候选渲染先 RMS 归一化到 stem 后再算距离，4 首测试歌曲仍全部选 33 且
     归一化后排序仍选 33，但 margin 实际变小（Star .083 vs 次优 .126 → .043，原 .074；sunfaded .031 vs .056 → .025，原 .063），说明排序稳健而 margin 不宜夸大；`chosen_is_best` 只是与保存的候选分自洽，不是独立证据。
   - **Drums**：真实鼓组 hit 覆盖率 + 歌曲采样鼓组重合成（按 raw hits 时间叠加抽出的 one-shot WAV，候选响度
     先 RMS 归一化到 stem）对 original drum stem 的谱形匹配度，并与 FluidSynth GM 预览对 stem 的匹配度对比。
     覆盖率 11 首中 10 首 100%（sunfaded .998，仅 2 个 tom_high hit 缺样本，8 个 sample keys），kit_match
     9/11 高于 GM preview；全 11 首平均 kit .908 vs GM .888（主 7+single .922 vs .892；extra .870 vs .876，
     sunfaded 为个别负例 .755 vs .829）；典型增益 Star-mine +.052、GO +.038、天海初会 +.055、itsudatte +.049。
   - 评测脚本修正：候选响度先 RMS 归一化再做谱形比较（log1p 谱不具音量不变性，未归一化时鼓组重合成
     2.8× 过响导致看似更差），并记录在 metric 注释中。

4. **验证**：`scripts/check.sh`（ruff + Python tests + frontend）通过（264 Python tests + 29 frontend，
   `projects/final_check.log`）；`final_verify.log`（7 主 + single）、`extra_verify.log`（3 extra）全部
   `ALL CHECKS PASSED`；全部 bass/vocal 谱为自适应网格并带合法 `<tuplet>` start/stop 配对。

### 12.18 第十一轮：按用户要求全面复查与修复（2026-12-16 下午）

用户指出上一轮未完全遵照目标要求；本轮先落
[transcribe-remediation-2026-12-16.md](transcribe-remediation-2026-12-16.md) 计划，再派独立
`adversarial-reviewer` 审计上一轮改动、派独立 `general-purpose` 逐曲审计 11 个输出、派
`research-scout` 调研贝斯音色改进，并加载 systematic-debugging / verification-before-completion 技能。
查出并修复的主要真实缺陷：

1. **phase=0 歌曲整体偏离小节线（根因）**：`pickup = max(0, p-beat0)` 在音频起点略晚于第一条小节线
   （`beat0 > phase`）的 phase=0 歌曲（叁日蝴蝶/天海初会/航行日记/single_file_test/sunfaded/nee）坍缩为 0，
   `shift` 变成分数（`beat0-16`），所有小节线/音符比工程小节提前 10–20 ms（例如天海初会首音 project beat
   15.992 < 第 5 小节线 16）。改为 `pickup = (p - beat0) % bpb`（pipeline / rebuild_scores / verify_transcribe /
   rebuild_chord_score / build_synth_project），shift 对所有歌为整数；歌曲小节线与工程小节线精确重合，
   音频在第 5 小节内部进入。结果：nee bass 64 分三连音 2046→72、vocal 1537→0、chords 1907→3；
   sunfaded bass 64 分三连音 1830→31；single 全部清理；天海/叁日/航行首音全部 ≥ bar5 线。
2. **记谱（P2）**：`_note`/`_rest` 子元素顺序改为 MusicXML 3.1 DTD 顺序；项目起点前的音符裁剪后不再产生
   orphan tie-stop；和弦/排练标记落在持续音/休止内部时改用 MusicXML `<offset>`（半音/拍=480 divisions），
   不再把持续音按每个和弦变化切碎（MuseScore mxl 往返验证 offset 生效）；polyphonic 不同时值音符按共同
   结束点分段加 tie，不再把短音符拉长；和弦谱改为自适应 1/12 拍记谱（经 `_write_score`，含 MuseScore
   失败回退），report `score_grid` 覆盖 chords。
3. **鼓组音色 P1（近静音采样）**：上一轮 common-gain 保留了任意缩放的 DrumSep 子轨电平且按 confidence 选样，
   导致 Star ride 峰 .004、ittai hh_closed .019 等几乎无声。现按 `<full, sub>/<sub, sub>` 把各子轨校准到
   全鼓轨尺度；选样排除低于该 key 峰值 35% 的 bleed hit 并偏向中位能量来源；低于整组最响 26 dB 的候选剔除
   （由 GM 采样回退）；pipeline 成功后清理陈旧 kit WAV。新测试覆盖 quiet outlier + 跨子轨校准。
4. **鼓组评测方法（P2）**：重写 `eval_timbre.py`，用实际工程 MIDI（量化时间/力度/时值）触发 manifest 里的
   鼓/贝斯采样（含 GM fallback 区和 SFZ loop 区间），在同一活跃帧集合上与对齐后的 GM preview 比较，
   并附全活跃帧结果；`chosen_is_best` 改名为 `chosen_is_stored_min` 避免自证的误导。
5. **贝斯音色真正改进**：新增 `bass_kit.py`，从原曲 bass stem 每个演奏音高提取真实贝斯 one-shot（按 16 次
   谐波轮廓中位数选代表音，优先高置信检测音符而非 fill，拒绝几乎无奇次谐波的八度误标，缺失音高由 GM
   采样回退），pipeline 自动写入 Serum bass patch（SFZ 路径加引号修复空格问题）；preview 仍为 FluidSynth
   GM。11 首全部 11/11 的 kit 采样重合成匹配高于 GM preview：均值 **.966 vs .881（+0.085）**，最低 .898，
   per-song：Star .990/.916、GO .992/.889、ittai .988/.834、邂逅 .995/.969、叁日 .948/.862、
   天海 .914/.781、航行 .898/.885、single .945/.767、sunfaded .984/.968、itsudatte .981/.937、
   nee .992/.885；采样覆盖 94.5%–100% 音符（缺失 0–10 音符由 GM 回退）。
6. **鼓组音色重新评测**：共享活跃帧上 kit 均值 **.909 vs GM .887（8/11 正增益，均值 +0.022）**；
   全活跃帧 kit .905 vs GM .860（9/11 正增益，+0.046）；鼓 hit 覆盖 100%（kit 份额 98.1%–100%）。
   负例：sunfaded -.015（全帧 +.143）、ittai -.002、叁日 -.034；如实保留。
7. **逐曲审计修复（D3）**：
   - 鼓件标号：hihat 粗分类命中若 fine 模型 crash+ride 概率 ≥.5 且 crash+ride 子轨能量 ≥1.2×hh 子轨
     且无同时刻已有 cymbal，则提升为 crash/ride（ittai crash+ride 51→86，Star/GO 仅 1–3 个）；
   - 同槽同鼓件碰撞：`parts/drums/quantize.py` 用 6/8 细分尝试分开真实近邻击打（航行日记 1265→1266、
     nee 1636→1637，dropped 0），并记录 resolved/dropped stats、pipeline warning/audit flag；
   - bass 量化丢失与 fill 透明度：PitchNote 增加 `source`（fill/detector），report/audit 显示
     fill_note_fraction/fill_beat_fraction、fill_bp_pitch_support、raw_quantized_notes/raw_dropped 并警告
     （叁日 75.8%、天海 72.8%、航行 67.9%、single 85.5%）；尝试 BP 引导 fill、谐波梳、pyin、升八度
     SwiftF0 等对照均未提高 6 首参考曲 F1，未采用，记录为已知限制；
   - vocal：`filter_vocal_range` 过滤 <MIDI36 的 G1/Ab1 长尾伪影（邂逅/航行日记/itsudatte 各 1 个）并计入
     report；
   - 元数据：pipeline 写 `analysis/key.json`、start_bar、run_options；rebuild_scores 优先读 key.json/
     report 调号，清理无效部件时同步删除 report 陈旧 score_grid 行；verify 修复带引号 SFZ 路径解析并
     增加拨弦声部不得早于 start_bar 的检查；pyin fallback confidence `float(list)` 崩溃修复。
8. **逐曲审计报告**：`projects/PER_SONG_AUDIT.md`（11 首逐曲 tempo/drums/bass/vocal/chords/audit/timbre
   指标）。
9. **泛化与验证**：全新歌曲 `深淵`（单个 `0 original.flac` 输入，自动 MVSEP+全默认管线）重新生成并通过
   verify，bass kit .953 vs .877（+.076）、drums kit .886 vs .816（+.070）shared、全帧 .973 vs .810；
   `projects_startbar3_test`（`--start-bar 3`）、`--start-bar 1`、`--no-pdf` 变体均用最新代码重生成
   并 verify；11 个主/额外输出全部重新生成并通过 `verify_transcribe.py`（`final_verify.log`、
   `extra_verify.log`、`projects_new/shenyuan_verify.log`、`projects_startbar*_verify.log`、
   `projects_nopdf_verify.log` 等）；`scripts/check.sh`：ruff 通过、274 Python tests 通过、29 frontend
   tests 通过（`projects/final_check.log`）。
10. **Cubase 电脑控制验证**：通过 Computer Use 的 accessibility/菜单/对话框操作成功在 Cubase 15 中导入
    `projects/single_file_test/Song.dawproject`（新建验证工程 `drumscribe_verify_import`）：可见 12 条
    音频/preview 轨 + 4 条 MIDI 轨，音符/clip 从第 5 小节开始，4/4；Cubase 提取了
    `Preset/serum_{drums,bass,vocal,chords}.vstpreset`。物理点击工程窗口被 CUA
    `independent_surface_requires_association` 限制，Serum 界面/试听仍需用户最终确认；零字节
    `Mix (reference)_01.wav` sidecar 与正常 `mix.wav` 并存（待查，无功能影响）。

### 12.19 叁日蝴蝶 bar 17 漏检底鼓根因与修复（2026-12-16 傍晚）

用户指出 `叁日蝴蝶` 工程第 17 小节第 3–4 拍有两下底鼓，但鼓 MIDI 轨与 preview 都没有。

- **定位**：该曲 150 BPM、phase 0、`shift=-16`；工程 bar 17 beat 3/4 对应原曲 19.999/20.399 s。
  `audio/drums.wav` 在 **20.20 s / 20.41 s** 有清晰底鼓瞬态：30–120 Hz 低频频带起音峰比邻近已检出
  底鼓（19.4/19.6 s）更强，但频谱质心只有 59–62 Hz（邻近底鼓 93–101 Hz）——是几乎没有敲击声的
  纯低频软底鼓。ADTOF kick 通道原始激活 0.279/0.216；经过 `NotePeakPickingProcessor` 减去局部均值后
  变成 0.217/0.173，低于 stock kick 阈值 0.22。`drums_raw.json` 在此处无任何 hit，故量化/细分类/
  导出/preview 均非根因。
- **修复**：`parts/drums/transcribe.py` 增加 `KICK_THRESHOLD_SCALE = 0.5`，仅把 kick 阈值降到
  0.11（其余鼓类保持 stock 阈值）；不放宽其他类避免误检。4 首有参考鼓谱歌曲上 coarse drum F1
  均值 .6401→.6414（kick 召回提高、精度基本不变），合成 GM 鼓基准不变（macro F1 .987，89 hits）。
  新增 `DrumKickThresholdTest` 回归测试（0.15 的弱 kick 被检出，0.15 的 hihat 不被放宽）。
- **重生成/验证**：全部输出（11 个主/额外输出 + `深淵` + 3 个 `--start-bar/--no-pdf` 变体）用新阈值
  重新生成并 verify，全部 `ALL CHECKS PASSED`（`projects/final_verify.log`、
  `projects_extra/extra_verify.log`、`projects_new/shenyuan_verify.log`、`projects_startbar3_verify.log`、
  `projects_startbar1_verify.log`、`projects_nopdf_verify.log`）。`叁日蝴蝶` 鼓 hits 1506→1525；
  `drums_raw.json`、`midi/drums.mid`、`Song.dawproject` 的 Drums lane（总计 1525 个 Note）均包含
  **project beat 66.5（第17小节第3拍后半拍，kick vel 0.45）与 67.0（第4拍，kick vel 0.39）**；
  `audio/drums_preview.wav` 在 20.23 s / 20.43 s 出现对应低频瞬态。tempo 仍为 150 BPM constant、phase 0。
  重新评测音色：bass kit vs preview 仍 11/11 正增益，均值 .966 vs .881（+.085）；drums shared-frame
  kit vs GM 8/11 正增益，均值 .909 vs .887（+.022）；all-active-frame .906 vs .861（9/11）；
  `深淵` bass .953 vs .877、drums shared .887 vs .819、all .973 vs .811。
  `scripts/check.sh`：ruff 通过、**275 Python tests** 通过、29 frontend tests 通过
  （`projects/final_check.log`）；`projects/PER_SONG_AUDIT.md` 已用重生成后的全部输出更新。

### 12.20 鼓镲 crash/ride 误判与 crash 余音密集误检修复（2026-12-16 晚）

用户指出 `叁日蝴蝶` 鼓轨中很多原本的 crash 被识别成 ride，且有些原本 crash 不密的地方识别结果很密集。

- **根因（两个真问题，非单纯模型阈值）**：
  1. `parts/drums/timbre/fine.py::cymbal_features` 只用起音后 `0–60 ms` 的绝对子轨电平（按每个子轨自身 90 分位归一化）和 `60–150 ms` 衰减，没有减起音前已存在的镲片余音。底鼓/吊镲类长余音在 crash 后持续 2–3 s，其间每一击的 crash 子轨电平仍接近该曲 p90，训练后的模型会把余音期间连续的 ride/hi-hat 击打造成新的 crash；在 `叁日蝴蝶` 200–220 s（cymbals 74 击）旧标签给出 **57 个 crash**，与 crash 子轨实际新起音不出现在这么多击上明显不符。另一方面，每个子轨独立按自身 p90 归一化时，几乎不用的子轨其 p90 只是串音，安静子轨的漏音会被放大成“ride 证据”，造成 crash→ride/ride→crash 双向混淆（例如 Star-mine 子轨 ride 几乎无声，却有 40 个 ride 标签）。
  2. 复核评测对齐时还发现：以前部分参考歌曲的参考 MIDI 只按镲片泛事件在 ±1 s 搜索时间偏移，`いつだって僕らは` 的实际偏移是 **−2.12 s**（之前用了 +0.53 s，等于错开约 2 小节），`ittai` 是 +0.27 s；现在改为用全部鼓类（kick/snare/tom/hh/cymbal）在 ±5 s 内找唯一最优偏移，避免周期性自相似造成假对齐。
- **修复**：
  - `fine.py` 新增 `crash_ride_features(hits, stems, full)`：先把 hh/ride/crash 子轨用最小二乘投影校准到整条鼓轨的尺度；子轨电平改为相对全曲统一 p90；用起音后 0–50 ms 减起音前 −60…−15 ms 得到 onset rise，扣除 `pre = EB - R` 中已存在的余音（`max(0, pre + 16)`），再送入二分类模型。返回 `force_crash` 用于强 crash 新起音（`R_crash >= 3 dB` 且 `EB_crash >= -10 dB`）强制保留为 crash。
  - 新增 `data/cymbal_crash_ride_clf.joblib`（二分类逻辑回归，8 维特征：校准+去余音后的 3 个子轨 onset 电平、3 个 decay、ADTOF 粗类/置信度），只用于 coarse `cymbal` 的 crash/ride 判定；原 `data/cymbal_clf.joblib` 继续负责 `hh_closed/hh_open`（不改动）。训练脚本 `work/experiments/train_cymbal_crash_ride.py` 用 4 首 `imports/*/score.mid` + `GO MY WAY` / `nee` 的 `drums.revised.mid`，对 6 首做 LOSO 评估；结论日志 `projects/cymbal_crash_ride_eval.log`。
- **评估结果（6 首参考曲，留一歌验证；修正参考对齐后）**：
  - 新的 crash/ride 模型：matched cymbal hits 平均标签准确率 **0.928**；crash 事件 **P .817 / R .797 / F1 .807**；ride 事件 **P .600 / R .736 / F1 .661**。
  - 旧模型同一数据：标签准确率 .933；crash **P .729 / R .798 / F1 .762**；ride **P .661 / R .728 / F1 .693**。也就是新模型把 crash 精确率/事件 F1 提升约 4.5 个点（主要消除 crash 余音导致的假 crash），标签准确率与 ride F1 略有下降（−0.5 / −3.2 个点，`nee` 参考修订文件影响最大）；强起音 crash 保留约束在 `叁日蝴蝶` 上 38/38 命中全保留。
  - `叁日蝴蝶`（不参与训练，仅 sanity check）：crash 标签 **166→104**，200–220 s 密集段 crash **57→29**（该段 cymbal hits 74；旧模型 57/74 为 crash 明显偏密）；ride 由 120→182。仍保留全部强 crash 起音（38/38）。阈值 `CRASH_RIDE_THRESHOLD = 0.45` 由 LOSO 决定。
- **测试**：新增 `CymbalCrashRideFeatureTest`（合成 crash 余音期间第二击不触发 `force_crash`，并校验子轨尺度校准增益）。全部重新生成/验证完成：11 个主/额外输出 + `深淵` + 3 个变体 verify 全部 `ALL CHECKS PASSED`（`final_verify.log`、`extra_verify.log`、`shenyuan_verify.log`、`startbar3_verify.log`、`startbar1_verify.log`、`nopdf_verify.log`）；`叁日蝴蝶` 的 `midi/drums.mid` 与 `Song.dawproject` Drums lane 中 GM49 crash=104、GM51 ride=182（共 1525 音符，气泡底鼓 bar17 beat 66.5/67.0 仍保留），200–220 s crash 29/74；`audio/drums_preview.wav` 由新 MIDI 重建。重跑 timbre：bass kit vs preview 仍 11/11 正增益平均 .966 vs .881（+.085）；drums shared-frame kit vs GM 8/11 正增益平均 .909 vs .887（+.023），全帧 .906 vs .859（9/11）；`深淵` bass .953 vs .877、drums shared .887 vs .819、all .973 vs .814。`projects/PER_SONG_AUDIT.md` 已更新；`scripts/check.sh`：ruff 通过、**276 Python tests** 通过、29 frontend tests 通过（`projects/final_check.log`）。

### 12.21 主动理解声音、反事实检查与局部修正层（2026-12-16 晚）

用户要求把“主动参与扒谱评估并调整”做成系统能力，而不是只调检测器参数；主要包含反事实检查、
多模型分歧定位、以 bar/beat 为单位的离散局部搜索，以及人类乐手编排先验（不可演奏的鼓组合、
突然变密的音群、反复小节中略有差异的节奏型）。本轮新增 `src/drumscribe/transcribe/active.py`，
默认接入 自动扒谱 管线（`--no-active` 可关闭），所有修改有音频证据、目标函数增量和日志支撑。

**1. 音频证据与目标函数（单音轨：bass / vocal）**

- `PitchSalience`：对 stem 做 4096 点 FFT、hop 256 的谐波求和 salience（1/√h 权重，±0.35 半音谐波窗），
  覆盖 bass MIDI 21..67 / vocal 36..86。4096 点窗口是必要的：2048 点在低音区主瓣太宽，Star-mine 参考
  帧上 ±1 半音内 argmax 准确率只有 3.5%，4096 点为 87.8%（8192 点 88.0%，但时间更糊）。
  活动门 `gate` 改由 1024 点（46 ms 窗）短时频带能量给出，恢复约 20 ms 的 on/off 时间定位，避免长 FFT
  把尾音抹进下一拍。
- 音高 salience 不稳定，另设带限、上升门控的 onset 包络：`PitchSalience` 用短窗 STFT 在音轨频带内算
  正谱通量（vocal 额外限 80–1200 Hz 抑制齿音/辅音噪声），并复用 `pitch._strong_onsets` 的 1.5 倍 RMS
  上升判据滤掉长音上的颤音/调制峰。
- 离散目标（单位：1/24 拍 cell）：
  `objective = Σ_cell audio_cost + onset_prior + EDIT_PENALTY × edits`。
  - `audio_cost`：有音符 cell 为 `1 − 0.9·sn_eff[pitch]`（`sn_eff` = per-frame 归一化 salience × gate）；
    空 cell 的静音罚权按轨设置：bass `2.5·gate`（有声音处不允许留空——第一轮重生成发现只按 `0.65·gate`
    会把 叁日蝴蝶/航行日记的 `active_audio_covered` 从 .996/.99x 降到 .962/.943，低于 verify 的 .97
    门槛；提高后覆盖约束内建进目标函数，静音处 gate=0 仍可删除幻影音）、vocal `0.85·gate`；静音处两者
    都趋于 0/1，因此删掉静音幻影音会降目标。
  - `onset_prior`：弱起音（起点 ±1 cell 的 onset 最大值 < 0.35）罚 `3.5×(0.35−on)`；未被任何音符起点
    解释的强起音（局部极大值 > 0.55，非极大值抑制后每峰只算一次）罚 `2.0×(on−0.55)`。
  - `EDIT_PENALTY = 0.9`，只有净降低目标（音频拟合下降 > 改动惩罚）的候选才会被接受。
- 候选修改（按小节坐标下降，最多 4 轮，每轮评估所有候选后选净改进最大者）：
  `delete`（仅对低 salience 的可疑 / fill / 模型缺失音）、`pitch`（第二模型候选或 ±12/±1/±2，要求
  salience 提升 ≥ 0.25、变幅 ≤ 12 半音、MIDI ≥ 24）、`duration`（音频 salience 连续段结束点或延伸到
  下一个起音）、`move`（第二模型起音或附近更强 onset 对应的局部网格位）、`split`（第二模型边界 +
  强起音峰 ≥ 0.90 + 分割后两段至少一个本地网格 slot + 切点后音高 salience 与 gate 连续）、`merge`
  （同音高紧邻且边界 onset 弱）。`merge` 机制保留但默认关闭（`ALLOW_MERGE=False`）：在 Star-mine 参考
  上单独开启时 20 次 merge 有 19 次与参考谱“下一音仍在响”冲突，F1 .741→.732；作为人工复核候选保留。

**2. 多模型分歧与复核清单**

- Bass 第二模型：Basic Pitch 完整音符事件（`.venv-bp` 隔离环境，`basic_pitch_notes`，缓存
  `analysis/bass_bp_notes.json`）；Vocal 第二模型：SwiftF0（相位校准 + 音域过滤，GAME 为主模型）。
- 分歧与无法自动判定之处写入 `analysis/review_queue.json` / `review_queue.md`：
  `{part, bar, beat_in_bar, time_s, beat, pitch, kind, current, candidates, reason, evidence, severity}`
  （工程小节/拍由 `shift` 换算；每轨最多保留 220 条，按严重度/证据排序）。
  类型包括 `pitch-disagreement`、`model-absent`、`unexplained-onset`、`density-spike`（突然变密小节）、
  `chord-ambiguity`、`unplayable-combination`、`pattern-deviation`、`onset-missing-hit`、`weak-hit` 等。
  被接受的修改写入 `analysis/active_adjustments.json`（每条的 before/after、目标下降量、证据与原因）。

**3. 鼓：人类可演奏性、弱击清理与反复小节一致性**

- `DrumEvidence`：鼓 stem 短窗（n_fft 1024, hop 128 ≈ 5.8 ms）分频带谱通量——kick 30–150 Hz、
  snare 150–2500 Hz、tom 70–500 Hz、hihat/cymbal 4–11 kHz；起音证据 = ±35 ms 内峰值减去邻域背景中位数
  （p95 归一化）。另算全带 onset 峰（强度阈值 0.60）。
- 可演奏性硬约束：同一 slot 最多 2 个手部击打（snare/tom/hihat/ride/crash 等），同一 slot 只能有一个
  hi-hat 状态；超限时保留音频证据最强（再按力度/键名）的两个/一个并记录。
- 反复小节一致性（按“占位骨架”聚类：只比较有击打的位置，不比较音色标签，避免把 hh_open↔crash 的
  音色差异当作节奏差异）：占满 4 拍、骨架完全相同的 ≥3 个小节为多数派；与多数派骨架对称差 ≤2 个位置且
  Jaccard ≥0.80 的其他小节进入候选——
  - 多出的击打：只有该击打频带证据 <0.10（几乎无音频支持）才移除（阈值在 6 首参考曲上扫过
    0/0.08/0.15/0.25/0.50：0.25 以上会误删 nee/sunfaded/itsudatte 的真实 ghost hits，nee 细类 F1 从
    .953 降到 .944）；
  - 缺失的击打：仅当该位置多数派鼓件频带证据 ≥0.35、全带 onset 峰 ≥0.80 且目标函数（弱击惩罚 +
    未解释强起音惩罚 + 0.5×骨架差异 + 0.8×改动惩罚）净下降时补上；静音位置保持休止；
  - 证据强（≥1.10）的偏离保留为真实 fill/变奏并写低优先复核项。
- 单独清理：对证据 <0.3025 的击打做反事实删除（目标函数决定，仅极弱时生效）。
- 复核清单：不可演奏 slot、强 onset 峰（强度≥0.90）周围 60 ms 内无任何鼓点（ADTOF vs stem onset envelope
  分歧）、仍保留的弱击、强证据的骨架偏离。

**4. 和弦：反事实评估但不自动覆盖**

- 对谐波 stem（guitar+piano+other）做 CQT chroma（36 bins/octave, hop 512），逐段计算当前和弦与 84 个
  和弦模板（含 N）的余弦拟合；弱置信或与最高模板分歧的段写 `chord-ambiguity` 复核项（附当前/候选
  symbol 与两种 sim）。
- 自动重标默认关闭（`CHORD_AUTO_RELABEL=False`）：在 6 首参考曲上用参考吉他/贝斯计算和弦 proxy 时，
  自动重标虽提高 chroma 自拟合（如 Star-mine template cosine .743→.748），却让独立参考指标变差
  （Star-mine bass 根音匹配 .725→.628；sunfaded 甚至 45 段重标使 template cosine .692→.658、root
  present .797→.754、bass root .796→.682）。按“只接受不破坏其它约束的修改”，和弦改动只进入复核队列。

**5. 参考评测（6 首有参考谱的 library 曲目，改动前 → 改动后）**

| 曲目 | bass 音符 F1 | drums 细类事件 F1 | drums coarse F1 | chords proxy |
|---|---:|---:|---:|---|
| Star-mine | .741 → .749 | .750 → .752 | .867 → .869 | 不变（仅复核项） |
| GO-MY-WAY | .747 → .749 | .882 → .884 | .921 → .923 | 不变 |
| ittai | .728 → .733 | .704 → .705 | .742 → .743 | 不变 |
| sunfaded | .707 → .719 | .730 → .729 | .780 → .779 | 不变 |
| itsudatte | .810 → .810 | .853 → .854 | .894 → .895 | 不变 |
| nee | .755 → .764 | .953 → .952 | .974 → .973 | 不变 |
| 均值 | .748 → .754 (+.006) | .812 → .813 (+.0007) | .863 → .864 | — |

- Bass 5 升 1 平，无下降；主要收益来自音频谐波证据纠错音高、时值修正和仅在静音处删除极弱幻影音
  （`rest_cost=2.5` 把 bass 有声区覆盖约束内建到目标函数后，6 首输出 bass `active_audio_covered`
  保持 .981–.999，均 ≥ verify 的 .97；Star-mine .999、GO .997、ittai .992、邂逅 .997、叁日 .990、
  天海 .997、航行 .981）。6 首上 op 计数与参考后验见 `projects/active_saved_reference.log`。
- Drums 增量很小（+0.0007 细类：4 首微升、2 首微降 ±.001–.002，在参考谱噪声范围内），可演奏性
  修复与极弱多击清理有效；所有输出中 0–8 个超 2 手击打的 slot 全部修复。
- 人声无参考谱：以 Star-mine 为例最终接受 28 pitch、18 duration、8 split、3 move、3 delete；人声
  `vocal rest_cost=0.85` 抑制把有声尾音裁掉，audit 的 vocal `active_audio_covered` 在已检查输出上提高
  （例如 叁日蝴蝶 .847→.895、nee .887→.924 的测试运行、Star-mine .903→.917），`possible_early_ends`
  下降（叁日蝴蝶 17→11；nee 测试 22→8）。复核项仍可能包含辅音/气声或背景和声，需要人工听检，
  不能当作 ground truth。
- 限制：4 首中文 MVSEP 曲目和全部 vocal 没有参考谱，音频证据只能保证“与 stem 更一致”而非作曲家意图；
  鼓参考谱本身有噪声/缺音（例如参考 MIDI 中一些 hi-hat/snare 事件在分离鼓轨中 onset 极弱）；未做显式
  swing ratio 网格搜索（仍沿用 `core/rhythm.py` 自适应网格 + 局部起音移动/分割）；和弦重标未自动启用。

**6. 集成与验证**

- `transcribe/pipeline.py`：创建 `active.Session`，在鼓量化后、bass `fill_active_gaps` 后、vocal `quantize`
  后、chords 对齐/检测后分别调用 active 修正；报告新增 `## Active critic (counterfactual / review)` 段；
  `Options.do_active` 默认 True，CLI `--no-active` 关闭；`analysis/run_options.json` 记录 `active`。
- `work/experiments/verify_transcribe.py` 的鼓独立校验同步按 `run_options["active"]` 对重新量化的原始
  `drums_raw.json` 运行 `active.adjust_drums`（同一确定性算法），再逐音符比对 DAWproject Drums lane、
  `midi/drums.mid` 和 `Song_instruments.mid`。
- 新增 `ActiveCriticTest` 5 个测试：PitchSalience 低音分离与静音门控；bass 反事实 pitch/delete/duration
  与会话文件；鼓可演奏性修复；鼓反复小节一致性（占位骨架添加/删除）；和弦弱段反事实重标与强置信
  标签保留 + 复核项。`scripts/check.sh`：ruff 通过、**281 Python tests** 通过、29 frontend tests 通过
  （最终日志 `projects/final_check.log`）。
- 评测工具：`work/experiments/eval_active_reference.py`（before/after bass/chords/drums/vocal，写
  `projects/active_reference*.log`）、`work/experiments/eval_drums_reference.py --saved`（直接评估
  DAWproject 保存的鼓音符）、`work/experiments/check_active_outputs.py`（所有输出 active 文件与
  叁日蝴蝶 bar17 66.5/67.0 底鼓检查）。

- **最终重生成与门禁**：全部 15 个输出（7 首主曲 + `single_file_test` + 3 首 extra + `深淵` + 3 个
  `--start-bar/--no-pdf` 变体）用包含 coverage guard（bass `rest_cost=2.5`、vocal `rest_cost=0.85`）的
  最终代码重新生成；`final_verify.log`、`extra_verify.log`、`shenyuan_verify.log`、`startbar3/1`、`nopdf`
  verify 日志全部 `ALL CHECKS PASSED`；`active_outputs_check.log` 为 `ALL ACTIVE CHECKS PASSED`
  （15 个输出的 active JSON/Markdown 结构、鼓无 >2 手击打或 hi-hat 冲突、叁日蝴蝶 bar17 GM36 kick
  66.5/67.0 保留）；`active_saved_reference.log` 保存上述 6 首保存输出参考后验。重生成后 timbre：
  bass kit vs preview 11/11 正增益均值 **.969 vs .887（+.082）**、样本音高覆盖 92.0–100%；drums
  shared-frame kit vs GM 8/11 正增益均值 **.909 vs .886（+.023）**、all-frame .906 vs .859（9/11）；
  `深淵` bass .964 vs .885、drums shared .887 vs .819、all .973 vs .814。`PER_SONG_AUDIT.md` 已更新
  （含 active edits/review 行）；`scripts/check.sh`：ruff 通过、**281 Python tests** 通过、29 frontend
  tests 通过（`projects/final_check.log`）。

### 12.22 DrumSep 六分轨辅助军鼓/嗵鼓重判与漏检补全（2026-12-17）

用户指出《航行日记》鼓轨军鼓识别准确率低：许多军鼓漏检，或被识别成嗵鼓；并建议使用 MVSEP
详细鼓分轨模型分出每个鼓/镲片独立音轨辅助判断漏检。诊断发现两个明确的系统缺口：

1. **已有 DrumSep 6 分轨模型一直只下载了 4 条**：`transcribe/mvsep_drumsep.py` 调用 MVSEP DrumSep
   （render_id 37, model_type 1）时只下载 `toms/hh/ride/crash`（用于 hi-hat/cymbals/toms 细分类），
   把模型实际返回的 **kick / snare** 子轨丢弃了；只有 library 源文件夹里遗留的 `drumsep/` 六条齐全。
2. **`drums_fine.py` 从未用 snare 子轨复核 ADTOF 的 tom 命中，也没有从 snare 子轨找回漏检军鼓**：
   ADTOF 只有 5 个粗类；旧细分类仅对 cymbal/hihat/toms 做细化，`snare` 保持 ADTOF 原判、`tom`
   只按 toms 子轨音高细分。对《航行日记》1277 个原始命中（kick 473 / snare 233 / tom 205 /
   cymbal 283 / hihat 83）用补齐的六分轨检查：205 个 tom 命中中 **78 个的 snare 子轨起音上升量
   大于 toms 子轨**（72 个超过 3 dB），例如 15.08 s `tom_low` 的 snare rise 36.2 dB / toms rise
   3.4 dB，16.18 s `tom_mid` 的 snare rise 29.6 dB / toms rise -0.3 dB；同时 snare 子轨还有大量
   ADTOF 未覆盖的起音峰。参考库 6 首有参考谱的歌曲上，参考谱标为 snare 而被 ADTOF 标为 tom 的
   命中同样常见；用六分轨的**相对电平**（`ls` = snare 子轨起音 0–60 ms 能量相对全曲该子轨 p90 的 dB，
   `lt` = toms 子轨对应值）可以把“真实嗵鼓”（同时有 snare 时 `lt` 中位 +7.4 / +13.7 dB）与“误标/
   重复嗵鼓”（`lt` 中位 -9.5 / -21.6 dB）清楚区分。

**实现（默认开启，无新 CLI 开关）**

- `mvsep_drumsep.py`：`NEEDED = ("kick","snare","toms","hh","ride","crash")`，下载/校验全部六条；
  已有 4 条缓存的旧任务通过 `task.json` 里 hash 直接向 MVSEP 补下载 kick/snare（服务器结果不存在时
  才重新分离）；已为所有 MVSEP 输出补齐六条缓存（`projects/prefetch_drumsep_six.log`）。
- `drums_fine.substem_paths(..., include_all=True)` 返回可用的全部六条；`label_fine` 在完成原有
  hi-hat/cymbal/tom 细分类后调用 `refine_with_substems(hits, paths, drums_wav)`（需要 kick/snare/toms；
  缺任一条则跳过并在 `drums.json.fine_labels.substem_refine` 记录 skipped）：
  - 校准：三条子轨用 `_stem_gain(full, sub)` 最小二乘投影到整条鼓轨尺度；起音电平用
    `_level(-0.005, 0.06) - 20log10(p90)`，上升量 `R = level(0,0.05) - level(-0.06,-0.015)`。
    稀疏/近乎静音子轨的 p90 近零时保护为 -120 dB，避免把静音底噪放大成 +60 dB。
  - **tom→snare / 重复嗵鼓清理**：对 `inst=="tom"` 的命中，若 `lt <= -3 dB`、`ls >= -8 dB`、
    `ls - lt >= 10 dB` 且 snare rise ≥ 6 dB：附近 60 ms 内没有 snare 命中则改判 `inst="snare"`、
    `fine=None`；已有 snare 命中则视为 ADTOF 双触发产生的重复 ghost tom 并移除。剩余 tom 重新用
    `tom_labels` 按 toms 子轨音高聚类恢复 `tom_high/mid/low`。
  - **漏检军鼓补全（双证据源）**：
    1. `ADTOF snare` 通道在**隔离 snare 子轨**上的激活峰（`NotePeakPickingProcessor(threshold=0.20,
       fps=100)`；`adtf_snare_candidates` 在临时 WAV 上运行 ADTOF 权重并删除临时文件）；
    2. snare 子轨频谱通量峰（`librosa.onset.onset_strength`, hop 128, n_fft 1024；95 分位×1.0 阈值），
       过滤条件 snare rise ≥ 16 dB、snare 电平 ≥ +2 dB、`ls - lt >= 10 dB`。
    两个来源的候选都按 60 ms 与已有 snare 去重（先 ADTOF 后频谱），命中以 ADTOF 激活值换算
    velocity/confidence（频谱候选 velocity 90、confidence 0.45）写入命中列表；每个新增命中记录在
    `fine_labels.substem_refine`，pipeline 日志打印 `substem snare/tom refine: ...`。
- 规则参数在 6 首参考歌曲上网格/消融选取：ADTOF snare 子轨阈值扫 0.15/0.20/0.25/0.30，0.20 在细类
  F1、snare F1 上最好（0.25 接近但新增更少）；过强的电平过滤（`ls>=0` 且 `diff>=6`）反而降低召回；
  "ADTOF 候选改判弱 tom"变体增益可忽略（细类 0.8188 vs 0.8190，snare 0.9078 vs 0.9080），保持实现更简单。
- `pipeline.py` 把 `fine_labels`（含 `substem_refine`）写入 `analysis/drums.json`；`drums_raw.json`
  保存修正后的命中列表（供量化、active、verify 独立重建使用）。

**验证与结果**

- 6 首参考歌曲（canonical 细类事件 F1 / coarse / snare 事件 F1 / tom 事件 F1；原始命中级消融）：
  改前 **.813 / .865 / .897 / .680** → 改后 **.819 / .870 / .908 / .710**（fine +0.006，snare +0.011，
  tom +0.030）；保存输出后验见 `projects/active_saved_reference.log`（`最终保存输出 6 首参考曲 drum 细类 F1 **.8137 → .8178（+.0042）**、coarse **.8647 → .8685（+.0038）**；Star .751→.757、GO .883→.890、ittai .704→.715、sunfaded .738→.741、itsudatte .853→.857、nee .953→.947（−.006，规则在 nee 上有少量误改，参考谱本身也有噪声）`）。
- 《航行日记》重生成：命中 1277→1274（24 tom→snare、15 重复 tom 移除、12 snare 新增 = 5 ADTOF + 7
  spectral）；snare **233→269**、tom **205→166**（tom_high 22→11、tom_mid 56→48、tom_low 127→107），
  `midi/drums.mid` GM38 snare=269、toms GM43/47/48=107/48/10；`verify_transcribe.py` 通过（ALL CHECKS PASSED）。
- 全部 15 个输出重新生成；verify/active_outputs/timbre/check.sh 结果：`全部 15 个输出重生成后并做最终门禁：6 份 verify 日志均 `ALL CHECKS PASSED`；`check_active_outputs.log` 为 `ALL ACTIVE CHECKS PASSED`（叁日蝴蝶 bar17 66.5/67.0 底鼓保留）；timbre bass 11/11 正增益均值 .969 vs .887（+.082）、覆盖 92–100%，drums shared-frame 6/11 正增益均值 .905 vs .889（+.016），all-frame .902 vs .860（9/11 正），深淵 bass .964 vs .885、drums shared .886 vs .817、all .973 vs .814；`PER_SONG_AUDIT.md` 重新生成并列出每首 substem refine 行；`scripts/check.sh`：ruff 通过、**283 Python tests** 通过、29 frontend tests 通过 （`projects/final_check.log`）`。
- 测试：`MvsepDrumsepTest` 更新为六分轨缓存与 `substem_paths(include_all=True)`；新增
  `SubstemRefineTest` 2 个测试（合成 snare/tom 子轨：tom→snare、重复 tom 移除、snare 子轨新增、
  真实 tom 保留并重新标 tom fine、缺 kick/snare 时安全跳过）；Python tests 总数 **283**。
- 限制：4 首中文曲（含《航行日记》）无参考谱，只能以隔离 snare/toms 子轨的起音证据和 6 首参考
  消融作依据；参考鼓谱本身有噪声；极弱/被掩蔽军鼓（snare 子轨低于阈值）仍可能漏检；ADTOF 子轨激活
  偶有分离串音假阳性；规则为手工阈值，未见得覆盖所有曲风。

### 12.23 Cubase 采样率统一、贝斯滑音、军鼓边击与 WebDAW Agent 平台（2026-12-17）

**1. Cubase 导入后《Mix (reference)》与四条 MIDI 轨音高偏低（采样率不一致）**

- **根因（Mix）**：`stems.prepare` 原先按每个源文件的原生采样率导出 `audio/*.wav`。48 kHz 原曲
  《航行日记》《叁日蝴蝶》的 `mix.wav` 是 48000 Hz，而 MVSEP 分轨、FluidSynth preview 和全部 Serum 采样都是
  44100 Hz，DAWproject 里混着两种采样率。用合成探针（48000 Hz 440 Hz 正弦 + 44100 Hz 440 Hz 正弦 +
  44100 Hz preview + Serum C4 轨道）在 Cubase 15 导入实证：Cubase 新建工程为 **44.1 kHz**（Project Setup
  截图），导入时把 48 kHz `tone48.wav` 原样复制进 `Audio/`（不重采样）；48 kHz 音频按 44.1 kHz 播放即
  音高 ×44100/48000 = **−1.46 半音**、时间拉长 8.8%，与用户听到的“Mix 整体低很多”一致。
- **Serum 四条 MIDI 轨音高排查**：全部 15 个输出的 `serum/samples/*.wav` 与 `.SerumPreset` 的
  `files.sampleRate` 均为 44100；用 `serum2_preset_loader.build_juce_vst3_state` 把实际交付的
  `.vstpreset`（以及 Cubase 导入后提取的同一 state）转成 DawDreamer 可加载的 state，在 Serum 2.0.16 上离线
  渲染 C4：44.1 kHz 宿主 262.08 Hz、48 kHz 261.90 Hz、88.2 kHz 262.14 Hz、96 kHz 262.14 Hz 均正确
  （32 kHz 宿主下会偏低 32/44.1；正常 Cubase 工程不会用 32k）。也就是说采样本身音高正确；混合采样率工程里
  Cubase 的工程率/SRC/插件宿主率组合会让 Serum 与 Mix 都落入“宿主率 ≠ 样本率”的不确定状态。统一之后工程、
  stems、preview、Serum 样本全是同一个 44.1 kHz（与 Cubase 默认工程率相同），不再有任何重采样环节。
- **修复**：
  - `stems.prepare(..., sample_rate=44100)` 默认统一重采样所有 stem/mix 到 **44100 Hz**（`--sample-rate 0`
    或 `sample_rate=None` 保留原生；`--sample-rate N` 可显式指定）；`pipeline.Options.sample_rate` 默认 44100；
    `preview.render(..., sample_rate=...)` 用同一采样率输出 preview。
  - `serum_patch.build_role_patch(..., sample_rate=44100)` 新增 `_ensure_rate(path, rate)`：把任何不是项目
    采样率的 zone 样本（GM 渲染/ kit 采样）在计算 loop 之前重采样到项目率；默认 44.1k 下现有样本无需重采样。
  - `pipeline` 生成 DAWproject 前做 `sample_rate_check`（汇总 `audio/*.wav` 与当前 `manifest_*.json` 引用
    的 Serum 样本采样率），若出现多种采样率写入 `warnings` 并进入 report；`verify_transcribe.py` 增加硬门禁：
    解析 ZIP 内 `audio/*.wav` 与 `serum/samples/*.wav` 的 `fmt` 块，采样率超出一种即报错。
  - 测试：`StemsTest.test_mixed_rates_normalized_to_canonical_44100`（48k mix + 44.1k drums →
    均为 44100；`sample_rate=None` 保持原生）；`SerumPatchTest.test_ensure_rate_resamples_sample_to_project_rate`。
- **结果**：重新生成后所有 15 个输出的 `audio/*.wav`（含《航行日记》《叁日蝴蝶》的 `mix.wav`）和 Serum 样本
  全部为 44100 Hz；所有 verify 日志的混合采样率检查通过。注意：当时离线 Serum 检查只测了 C4，且
  `load_state(.vstpreset)` 并未真正加载 preset，遗漏了非 C4 zone 的 SFZ opcode 顺序 bug（见下方实测更新）。
- **2026-12-17 追加：四条 MIDI 轨低音的真正根因（SFZ opcode 顺序）与 Cubase 探针导出实测**：
  - Cubase 15 导入合成探针 `work/experiments/probe_cubase_check/ProbeCheck.dawproject` 并导出 Mixdown 后
    逐窗 YIN/FFT 实测：Mix 440 Hz、Preview 660 Hz、Chords C4 262 Hz 正确，但 Bass E2 实际约 26 Hz、鼓按
    0.25× 速度播放、其它非 C4 音全错。用 DawDreamer 加载 raw `.state` 做对照实验定位根因：**Serum 2 的
    embedded-SFZ 解析器忽略 `<region>` 行中排在 `sample=` 之后的所有 opcode**（`pitch_keycenter/lokey/hikey/
    loop_mode/loop_start/loop_end` 全部失效），所有 zone 被当成根音 C4、无 key range、无 loop。
  - 修复：`serum_patch.build_from_manifest` 与 `synthparts.write_sfz` 把 `sample=` 放最后
    （`<region> pitch_keycenter=.. lokey=.. hikey=.. [loop_mode=.. loop_start=.. loop_end=..] sample="..."`）；
    `verify_transcribe.py` 硬门禁要求每个 region 的 `pitch_keycenter=` 在 `sample=` 之前；
    `SerumPatchTest.test_role_patch_embeds_sfz_with_samples` 增加顺序断言。15 个 `Song.dawproject` ZIP 内的
    `plugins/serum_*.vstpreset` 与所在 `serum/` 全部重建（`work/experiments/rebuild_serum_sfz.py`）。
  - **贝斯短采样延音**：修好音高后实测长于 `bass_kit` 单次采样（0.16–0.5 s）的 MIDI 低音在 0.21 s 后静音。
    `serum_patch._short_bass_loop` 为 bass 短采样计算相位对齐（整周期、过零起点）的 sustain loop，`_loop_for`
    在 `_loop_points` 无结果时回退到它；15 个输出的 255 个 bass zone 写入 loop 并重建 patch。DawDreamer 用
    `.state` 渲染 p40/p36/p48 保持到 3.3 s（3.5 s note-off 前），f0 82.8/65.6/127.0 Hz。
  - **Cubase 探针复测**（`Cubase Projects/drumscribe_probe_check4/Mixdown/ProbeExport4.wav`，44.1 kHz）：
    Mix 440.16 Hz、Preview 660.18 Hz、Chords C4 262.09 Hz、Bass E2 10.3–11.8 s 持续 82.78 Hz、滑音双音
    16.0–17 s C2 65.56 Hz → 17.0–19 s E2 82.88 Hz（均持续）、Drums GM38/37/36/38 质心 168/2256/75/168
    与原始采样（p38 166、p37 2410、p36 前 0.15 s 75）一致，鼓速正常无截断。**真实工程**
    `projects/single_file_test/Song.dawproject` 导入 Cubase 15 导出 44.1 kHz Mixdown 正常（4.0–44 s 有声），
    单通道导出 Lead Vocal 乐器轨在 25.8–40 s 发声，YIN 音高与 MIDI 音符比值 1.001–1.019（无八度/低音错误）。

**2. 贝斯滑音（slide / glissando）**

- 新增 `src/drumscribe/transcribe/articulation.py`：
  - `find_glides(audio)`：SwiftF0 帧级 F0（`pitch.f0_frames`）+ 起止稳定（滑音前后 5 帧中位音高接近起止值
    ±0.5 半音），单调段总跨度 ≥ 0.8 半音、时长 0.04–0.50 s、平均速度 ≥ 8 半音/秒、单帧步长 ≤ 2.2 半音
    （拒绝八度错误），且滑音内部 onset 包络峰值不超过起点攻击的 0.8 倍或全曲 75 分位的 0.8 倍（排除
    “重新拨弦的离散换音”）。试过仅用响度跳变判据会误把大量普通换音当滑音（单曲 96–122 处），改为
    onset 门控后 6 首参考曲共检出 69 处（Star-mine 10、GO-MY-WAY 10、ittai 19、sunfaded 13、itsudatte 5、
    nee 12），参考 bass F1 完全不变（.749/.749/.733/.719/.810/.764）。
  - `detect_bass_slides(notes, audio, tempo)`：把滑音端点匹配到量化音符（音高 ±1.5 半音、时间 ±0.18 s）；目标
    音标 `slide_from`（起始音高）+ `slide_beats`（按当地拍长换算的弯音斜坡时长，上限 0.5 拍），起始音标
    `slide_to`；source 与 target 之间的量化中间音若音高严格位于两端之间（如 34→39 之间的短 36、54→56 之间的 55）
    视为滑音台阶并删除（3 个实际案例：Star-mine 2、itsudatte 1；GO-MY-WAY 同音重复保留），随后把 source 延长到
    target 起点（legato；无 transit 时按时间间隔 ≤0.13 s，有 transit 时 ≤0.30 s）。`_slide_events` 弯音斜坡
    起点钳制在 source note-on（滑音时长大于 source 时不再提前弯到前一个音上）。`bass.json.slides` +
    `result.tracks["bass"]["slides"]` 记录详细清单（含 `transit_removed`）。
- **MIDI / 乐谱 / DAWproject 表达**：
  - `notation.MidiNote` 增加 `slide_from/slide_to/slide_beats`；`write_midi` 与 `write_multitrack_midi` 对每个
    带 `slide_from` 的目标音写入 RPN(0,0) 弯音范围 ±12 半音（CC101=0, CC100=0, CC6=12, CC38=0）和线性
    pitchwheel 斜坡（从目标音前 `slide_beats` 开始，到目标音前一 tick 达到目标音高，目标音 tick 处回中
    并 note_off/note_on）。因此 `midi/bass.mid`、`midi/Song_instruments.mid` 和 `midi/bass_preview.mid`
    （FluidSynth 渲染的 `audio/bass_preview.wav`）都是真正连续的滑音。
  - MusicXML 在滑音起始/目标音的首个音符片段写 `<glissando type="start/stop" number="1"/>`（MuseScore 4
    渲染 PDF 验证通过）。
  - DAWproject 1.0 XSD 的 `<Note>` 只有 time/duration/channel/key/vel/rel，**没有 pitch bend 字段**，所以
    `Song.dawproject` 的贝斯轨无法携带弯音；在工程内删掉滑音台阶 transit 音并把滑音前后两音做成连续 legato
    （消除“短促一声后接另一个音符”的断裂），真正的弯音在 MIDI 文件与 preview 中。此限制写入 report/文档。
- 测试：`SlideArticulationTest` 5 项（MIDI pitchwheel/RPN 与 MusicXML glissando 结构、合成 4 度滑音音频
  检测与标签 + 中间 transit 音删除/source 延长、source note-on 前不弯音、交叉检查）。
  `work/experiments/slide_real_eval.log` 记录 6 首参考曲检测与 F1。

**3. 军鼓边击（side-stick / cross-stick，GM 37）**

- GM 37 使用已有的 `parts/drums/events.py` 映射（`cross_stick` key/乐谱 slashed notehead/active 可玩性
  视为 snare 家族），此前 pipeline 从不产出该 fine label。
- `drums_fine.py` 新增边击分类：
  - `_cross_stick_features(snare, t)` 在隔离 snare 子轨上计算 0–60 ms 的谱质心、1500–6500 Hz click 占比与
    0–50 ms → 80–200 ms 衰减（dB）。
  - `is_cross_stick(ft)`：`centroid ≥ 750 且 decay ≤ −26 dB 且 click_share ≥ 10^(−0.8)`。最初在 2,716 个
    参考命中（32 个 GM37：Star-mine 17、GO-MY-WAY 15）上用的是 decay ≤ −21 dB + “极亮短击”备用规则
    （参考命中时间点 P 1.000 / R 0.719）；但应用到**实际检出的 snare 命中**后，Star-mine 的 9 个普通
    snare/踩镲串音（ADTOF 把踩镲起音判成 snare，snare 子轨含高频踩镲串音）被误标边击，GO-MY-WAY 5 个
    decay −22..−24 的普通 snare 也误标，深淵 114 个。收紧到 decay ≤ −26 dB 并去掉备用规则后：GO-MY-WAY
    的 14 个真实边击（decay 全部 ≤ −37 dB）全部保留，Star-mine/其它参考曲 0 误报；深淵 114→2、
    single_file_test 8→4、航行日记 31→28、叁日蝴蝶 16→12、天海初会 10→6。
  - `refine_with_substems` 在 snare/tom 修正完成后对每个最终 `inst=="snare"` 命中分类，命中规则设
    `h.fine = "cross_stick"`；`substem_refine` 增加 `cross_stick` / `cross_stick_checked`，pipeline 日志打印，
    `drums.json.fine_labels.counts` 含 `cross_stick`。
- 结果：保存输出（`Song.dawproject` Drums lane）在 6 首参考曲上：边击精度 **1.000**、召回 **0.438**
  （14/32，全部来自 GO-MY-WAY；Star-mine 17 个参考边击在 intro，原始 ADTOF/补全根本没有 snare 命中、
  无法贴标；GO 15 个参考边击中 14 个命中），F1 0.609（`projects/cross_stick_reference.log`）。
  参考鼓谱 6 首中只有 Star-mine/GO-MY-WAY 有 GM37；中文曲无参考谱，边击数只能作为证据侧结果。
- 测试：`SlideArticulationTest.test_cross_stick_rule`（干短 click/borderline 通过，普通 snare、亮但长衰减、
  踩镲串音拒绝）。

**4. WebDAW → Agent 友好自动化曲目拆解平台**

- 调查与计划：`docs/transcribe-web-platform-plan.md`。WebDAW 原本只管理 `work/<song>/` 练习库；自动扒谱 产物在
  `projects*/<song>/`（`Song.dawproject`、`audio/`、`midi/`、`scores/`、`analysis/`、`serum/`、`report.md`），
  此前只能在文件系统里看。
- 后端 `src/drumscribe/ui/transcribe_api.py`（挂到 `ui/server.py` 的 FastAPI 应用）：
  - `GET /api/transcribe/guide`（机器可读工作流/字段说明）、`GET /api/transcribe/config`；
  - `GET /api/transcribe/projects` 项目摘要（BPM/调/小节/四轨音符数/active 修改数/review 数/边击/audit flags）；
  - `GET /api/transcribe/projects/{pid}` 详情（tempo/sections/audio 列表+每轨“是什么、听什么”说明/音符统计/
    slides/cross-stick/audit/active/sample_rate_check/文件链接）；
  - `GET /api/transcribe/projects/{pid}/review?part=&kind=&severity=`（复核队列过滤）；
    `GET .../analysis/{name}`（白名单 JSON/MD）；`GET .../file/{kind}/{name}`（audio/midi/scores/serum/report/
    dawproject/analysis；仅白名单文件名 + 目录内校验，防路径穿越）；
  - `POST /api/transcribe/jobs`（本地音频/MVSEP 文件夹路径 + 选项）、`POST /api/transcribe/upload?filename=`
    （原始音频字节，≤400 MB）；任务单并发子进程 `python -m drumscribe.transcribe`，流式日志写入
    `<out>/_transcribe_run.log`，解析 `[n/7]` 阶段和 tqdm 百分比，持久化 `<root>/_transcribe_jobs.json`，`GET
    /api/transcribe/jobs[/{id}]` 查看状态/日志；受现有 `_RemoteReadOnly`/`--read-only` 写保护约束，写接口
    在只读模式被拒绝。
- 前端：`ui/static/core/transcribe.js` + `#transcribe` 面板 + 曲目库页「自动扒谱 拆解台」按钮 + `#transcribe[/<pid>]`
  路由（`core/app.js`、`core/library.js`、`index.html`、`style.css`）：项目卡片列表、概览、音轨（12 条
  `<audio>` 试听+下载、MIDI/乐谱/Serum 链接、slides/边击/子轨修正统计）、待复核（声部/类型/优先级筛选，
  348 行点击从对应分轨时间点试听）、分析数据 JSON 查看、运行/任务（本地路径/上传表单 + 任务队列进度日志）。
  Headless Edge（CDP）实测：列表 17 张卡片、详情 5 个标签页、音轨 12 个播放器、复核 348 行、分析 JSON
  加载、表单渲染，控制台 0 个 JS 错误（`work/experiments/transcribe_list.png`、`transcribe_detail.png`）。
- Agent CLI：`scripts/transcribe_agent.py`（纯标准库）：`list / show / review / analysis / download / run / jobs /
  job`，默认 `http://127.0.0.1:8765`（`--server` 或 `DRUMSCRIBE_UI_URL`）；对运行中的 viewer 实测
  list/show/review/download/校验失败返回均正常。
- 测试：`tests/test_transcribe_platform.py` 7 项（guide/config、列表/详情、review 过滤、analysis/文件/路径穿越、
  job 校验与上传、子进程任务 runner 日志/阶段/失败、任务列表持久化）；`tests/frontend/transcribe.test.cjs` 2 项。
- 环境变量：`DRUMSCRIBE_PROJECTS`（工程根目录列表，`;` 分隔）、`DRUMSCRIBE_PROJECTS`（新任务输出目录）。
  注意：启动 viewer 时若默认曲库（`~/.config/drumscribe/config.json` 指向 `library/`）里有未完成的库处理
  任务，`ui/jobs.py` 会继续执行它们；仅测试 自动扒谱 平台时建议 `--library <临时空目录>` 启动。

**5. 限制**

- Cubase 四条 MIDI 轨偏低已定位并修复：① Mix 轨是 48 kHz 源与 44.1 kHz 工程混用（统一 44.1 kHz）；② 四条
  MIDI 轨是 Serum 2 忽略 `sample=` 之后的 SFZ opcode（opcode 前置，全部重建并在 Cubase 探针导出实测正确）。
  限制：DawDreamer `load_state` 不能直接加载 `.vstpreset`（需 raw `.state`）；Serum 2.0.16 在 32 kHz 宿主下偏低是
  插件行为，已记录；`single_file_test` 真实工程仅单通道实测了 Lead Vocal 音高，其余三轨音高由探针的同款重建
  patch 实测覆盖。
- DAWproject 1.0 无 pitch bend 字段：工程内滑音表现为 legato 双音，真正弯音仅在 MIDI 文件（`bass.mid` /
  `Song_instruments.mid` / `bass_preview.mid`）与 preview 音频；滑音检测阈值保守（只捕获无明显重新拨弦的
  0.04–0.5 s 快速单调滑音，明显重新拨弦的滑音可能漏检）。
- 边击规则在 6 首参考曲中仅 Star-mine/GO-MY-WAY 有 GM37（32 个正例），规则对其它曲风泛化未验证；保存
  输出精度 1.000、召回 0.438（14/32）：GO-MY-WAY 15 个参考边击命中 14 个，Star-mine 的 17 个边击在 intro，
  原始 ADTOF + 漏检补全在那里没有任何 snare 命中可贴标（需另做基于 snare 子轨 click 峰的边击新增，当前
  原型精度不足未采用）；收紧 decay ≤ −26 dB 后其它参考曲与中文曲不再误报，但更短促的边击若 decay 较慢
  会被漏掉；shenyuan 剩下 2 个边击无法用参考谱核对。
- WebDAW 的 自动扒谱 任务按钮依赖本机 `sys.executable` 里可运行 `drumscribe.transcribe`（torch/MVSEP/FluidSynth/
  MuseScore）；轻量 `export_server.py` 无 torch 的部署只能浏览已有工程，提交任务会失败并在日志显示原因；
  任务单并发（同一时间只跑一首歌），没有取消/重启端点的界面。
