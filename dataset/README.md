# 手扒谱数据集

用户（鼓手）自己扒的鼓谱 + 对应原曲，用作 benchmark 和训练标注。清单在 [benchmark/songs.json](../benchmark/songs.json)。

```
dataset/songs/<id>/
  <原曲文件名>.flac        # 保留原名：work/<文件名>/ 是流水线输出目录
  [<原曲文件名> (inst).flac]
  score.mscz               # MuseScore 工程 = 标注（自动导出 MIDI 缓存到 work/_references/）
```

`dataset/songs/` 不进 git（音频）。标注说明：
- 参考谱不保证 100% 正确，但符合鼓手演奏逻辑（不会出现特别碎或不顺手的打法）
- 开镲 / 闭镲 / 脚踩、ride / bell / crash / china / splash、嗵鼓高中低、cross stick（GM 37）按 GM 记谱
- 有边击（cross stick）的地方会单独标出；rim shot 很少用、不单独标
- `mask`：按参考谱小节号排除不参与评测/训练的段落（例如没有认真标的电子鼓段落）

| id | 曲目 | BPM | 备注 |
|---|---|---|---|
| itsudatte | いつだって僕らは | 182 | |
| sunfaded | SUNFADED | 205 | lo-fi、复古鼓音色，时间较松；有 inst 版 |
| ittai | 一体いつから | 175 | 鼓轨里混有 clap / 电子打击乐；有 inst 版 |
| starmine | Star-mine | 197 | 开头（第 5–10 小节，已 mask）和第二遍主歌后半有电子鼓音色，未认真标 |
| butterfly | Butter-Fly | 165 | 弱起，第一个音在 0 s |
| callyourname | Call your name | 142 | 鼓 ~74 s 才进 |
| endroll | ENDROLL | 140 | |
| whereveryouare | Wherever you are | 87 | 慢歌，鼓 ~55 s 进；开镲多 |
| future | future | 143 | |

2026-10-13 加入后 6 首（Star-mine 起）。
