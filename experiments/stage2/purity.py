import json, collections, numpy as np, librosa
from pathlib import Path
from sklearn.cluster import KMeans
from sklearn.preprocessing import StandardScaler
from drumscribe.dev.analyze import load_reference
from drumscribe.parts.drums.events import Transcription
from drumscribe.parts.drums.timbre.features import SR, hit_features, snippet, N_MELS
from drumscribe.dev.timbre.evaluate import GM_FINE
from drumscribe.dev.timbre.library import FINE_TO_COARSE
mel_f = librosa.mel_frequencies(n_mels=N_MELS, fmax=SR/2)
hi = mel_f > 2000
def feat_variants(f):
    parts = f[:-2].reshape(3, N_MELS)
    return {"full": f, "highband": np.concatenate([parts[:, hi].ravel(), f[-2:]])}
for song in json.loads(Path("benchmark/songs.json").read_text()):
    work = Path("work")/Path(song["audio"]).stem
    tr = Transcription.load(work/"transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr)
    audio,_ = librosa.load(work/"drums.BS-Roformer-SW.wav", sr=SR, mono=True)
    rt = np.array([t for t,_ in ref.notes])
    for group, insts, valid in [("hihat+cymbal", ("hihat","cymbal"), {"hh_closed","hh_open","hh_pedal","crash","ride","ride_bell","china","splash"}),
                                ("snare", ("snare",), {"snare","sidestick"}),
                                ("tom", ("tom",), {"tom_high","tom_mid","tom_low"})]:
        hs = [h for h in tr.hits if h.inst in insts]
        F = np.stack([hit_features(snippet(audio, h.time)) for h in hs])
        lab = []
        for h in hs:
            idx = np.where(np.abs(rt-h.time) < 0.05)[0]
            r = {GM_FINE.get(ref.notes[k][1]) for k in idx} & valid
            lab.append(r.pop() if len(r)==1 else None)
        lab = np.array(lab, dtype=object); m = lab != None
        if m.sum() < 10 or len(set(lab[m])) < 2: continue
        base = collections.Counter(lab[m]).most_common(1)[0][1]/m.sum()
        out = []
        for name in ("full","highband"):
            X = StandardScaler().fit_transform(np.stack([feat_variants(f)[name] for f in F]))
            for k in (4, 8, 16):
                cl = KMeans(k, n_init=5, random_state=0).fit_predict(X)
                pur = sum(collections.Counter(lab[m][cl[m]==c]).most_common(1)[0][1] for c in set(cl[m]))/m.sum()
                out.append(f"{name} k={k}: {pur:.0%}")
        print(f"{song['title']:12} {group:13} n={m.sum():4} classes={dict(collections.Counter(lab[m]))}  majority={base:.0%} | " + "  ".join(out))
