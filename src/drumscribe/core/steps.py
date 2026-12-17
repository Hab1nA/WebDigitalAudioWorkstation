"""Processing steps of a song, each with a choice of algorithm, and which of their results are up to date.

    source.flac ─┬─ beats (tempo map, meter)
                 └─ stems ──┬─ drums (drum notes) ──┐
                            └─ drumsep (kit pieces) ┴─ fine (hi-hat / cymbal / tom labels)
                            └─ (later: other parts' transcription)

work/<song>/steps.json = {"settings": {"drums": bool}, "steps": {step: {"algo", "done", "inputs": {dep: done}}}}.
A step is stale when a step it depends on finished again after it ("inputs" no longer match), e.g. stems re-run with
another algorithm makes the drum notes, kit pieces and labels stale; the queue (ui/jobs.py) re-runs them. Songs from
before steps.json (made by the CLI) are read from their files as done with the default algorithms.

Run one step (the queue does this in a subprocess):

    python -m drumscribe.core.steps run <step> <song folder> [--algo ID]
"""

import argparse
import json
import shutil
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: no flock; msvcrt locks a byte range of the file instead
    fcntl = None
    import msvcrt

from . import audiofile

STEPS_JSON = "steps.json"


@dataclass
class Algo:
    id: str
    name: str
    rate: float  # seconds per second of audio on an M3 (progress / queue estimates)
    note: str = ""
    tag: str = ""  # stems: the file tag of its outputs (drums.<tag>.wav, stems.<tag>/, transcription.<tag>.json)
    cached: tuple[str, ...] = ()  # model files that must be on disk to run offline (else: downloaded on first use)

    def local(self) -> bool:
        return all((Path.home() / ".cache" / c).exists() for c in self.cached)


@dataclass
class Step:
    id: str
    name: str
    deps: list[str]
    lane: str  # "heavy": one at a time, minutes, uses the whole machine; "light": seconds, runs beside it
    algos: dict[str, Algo]
    default: str
    part: str | None = None  # "drums": skipped when the song's drum transcription is turned off
    desc: str = ""
    needs_hits: bool = False  # nothing to do when the drum transcription found no drums (vocals only, a ballad)


def _algos(*a: Algo) -> dict[str, Algo]:
    return {x.id: x for x in a}


STEPS: dict[str, Step] = {s.id: s for s in [
    Step("beats", "节拍 / 拍号", [], "light", _algos(
        Algo("beat_this", "Beat This!", 0.03, "拍点 + 重拍（判断拍号、小节线）", cached=("torch/hub/checkpoints/beat_this-final0.ckpt",)),
        # experiments/tempo/checkpoints.py: same average as final0 (0.930 vs 0.935 beat F), clearly better on the
        # song final0 does worst (Star-mine 0.874 vs 0.745) -> worth a try when the bar lines are off
        Algo("beat_this_final2", "Beat This!（final2）", 0.03, "另一个训练版本：平均和默认差不多，个别默认不准的歌更好",
             cached=("torch/hub/checkpoints/beat_this-final2.ckpt",)),
        Algo("librosa", "librosa", 0.02, "只有拍点、没有重拍：拍号默认 4/4，小节线要手动对齐"),
    ), "beat_this", desc="速度图：小节线、节拍器、循环吸附"),
    Step("stems", "分轨", [], "heavy", _algos(
        Algo("bs_roformer_sw", "BS-RoFormer-SW", 1.15, "6 轨（人声 / 吉他 / 贝斯 / 键盘 / 其他 / 鼓），镲片最好",
             tag="BS-Roformer-SW", cached=("audio-separator/BS-Roformer-SW.ckpt",)),
        Algo("htdemucs_6s", "HTDemucs 6 轨", 0.3, "6 轨，快约 4 倍，镲片和吉他差一些；首次使用需联网下载",
             tag="htdemucs_6s", cached=("huggingface/hub/models--adefossez--HTDemucs-6s",)),
        Algo("htdemucs_ft", "HTDemucs ft", 1.2, "4 轨（没有吉他 / 键盘，在「其他」里）；首次使用需联网下载",
             tag="htdemucs_ft", cached=("huggingface/hub/models--adefossez--HTDemucs-ft",)),
    ), "bs_roformer_sw", desc="各乐器的音轨（伴奏、跟练）"),
    Step("drums", "鼓谱识别", ["stems"], "light", _algos(
        Algo("adtof", "ADTOF", 0.06, "5 类：底鼓 / 军鼓 / 嗵鼓 / 踩镲 / 镲片"),
    ), "adtof", part="drums", desc="鼓 MIDI"),
    Step("drumsep", "鼓内分离", ["stems"], "heavy", _algos(
        Algo("mdx23c_drumsep", "MDX23C DrumSep", 1.15, "底鼓 / 军鼓 / 嗵鼓 / 踩镲 / ride / crash",
             cached=("audio-separator/MDX23C-DrumSep-aufr33-jarredou.ckpt",)),
    ), "mdx23c_drumsep", part="drums", desc="鼓的子轨，细分和试听用", needs_hits=True),
    Step("fine", "细分", ["drums", "drumsep"], "light", _algos(
        Algo("song_clf", "镲片 / 嗵鼓分类", 0.1, "开 / 闭镲、ride / crash、嗵鼓高 / 中 / 低"),
    ), "song_clf", part="drums", desc="鼓 MIDI 的细分类别", needs_hits=True),
]}
ORDER = list(STEPS)


# ------------------------------------------------------------------ state


def _path(song_dir: Path) -> Path:
    return song_dir / STEPS_JSON


@contextmanager
def _locked(song_dir: Path):
    """steps.json is updated by step subprocesses of the same song that may run at the same time (beats beside
    stems): a file lock around every read-modify-write."""
    with open(song_dir / ".steps.lock", "a+b") as f:
        if fcntl is not None:
            fcntl.flock(f, fcntl.LOCK_EX)
        else:
            # msvcrt locks a byte range from the current offset (the file may be empty): make it one byte long,
            # then retry the same byte until the other process unlocks it (LK_LOCK would give up after ~10 s)
            f.seek(0, 2)
            if f.tell() == 0:
                f.write(b"\0")
                f.flush()
            while True:
                f.seek(0)
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(f, fcntl.LOCK_UN)
            else:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def _read(song_dir: Path) -> dict | None:
    p = _path(song_dir)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except ValueError:
        return None


def _write(song_dir: Path, d: dict) -> None:
    p = _path(song_dir)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


_tr_cache: dict[Path, tuple[float, tuple[int, bool]]] = {}


def _tr_facts(p: Path) -> tuple[int, bool]:
    """(number of hits, any fine labels) of a transcription file, cached by modification time (asked often)."""
    m = p.stat().st_mtime
    hit = _tr_cache.get(p)
    if hit and hit[0] == m:
        return hit[1]
    hits = json.loads(p.read_text(encoding="utf-8"))["hits"]
    v = (len(hits), any(h.get("fine") for h in hits))
    _tr_cache[p] = (m, v)
    return v


def _has_fine(p: Path) -> bool:
    return _tr_facts(p)[1]


def _legacy(song_dir: Path) -> dict:
    """A song from before steps.json: what its files show, as done with the default algorithms."""
    tag = STEPS["stems"].algos["bs_roformer_sw"].tag
    tr_files = sorted(song_dir.glob("transcription.*.json"))
    tr_files = [p for p in tr_files if not p.name.startswith("transcription.revised")]
    done: dict[str, bool] = {
        "beats": (song_dir / "beats.json").exists() or bool(tr_files),
        "stems": bool(audiofile.glob(song_dir, "drums*")),
        "drums": bool(tr_files),
        "drumsep": len(audiofile.glob(song_dir / "drumsep")) >= 6,
    }
    done["fine"] = done["drums"] and done["drumsep"] and _has_fine(
        song_dir / f"transcription.{tag}.json" if (song_dir / f"transcription.{tag}.json").exists() else tr_files[0])
    steps = {}
    for s in ORDER:
        if done[s]:
            steps[s] = {"algo": STEPS[s].default, "done": 1.0, "inputs": {d: 1.0 for d in STEPS[s].deps}, "legacy": True}
    return {"settings": {"drums": True}, "steps": steps}


def load(song_dir: Path) -> dict:
    return _read(song_dir) or _legacy(song_dir)


def settings(song_dir: Path) -> dict:
    return {"drums": True, **load(song_dir).get("settings", {})}


def set_settings(song_dir: Path, **kw) -> dict:
    with _locked(song_dir):
        d = load(song_dir)
        d["settings"] = {**d.get("settings", {}), **kw}
        _write(song_dir, d)
    return d["settings"]


def algo(song_dir: Path, step: str) -> str:
    """The algorithm the step's current result was made with (else the default)."""
    return load(song_dir)["steps"].get(step, {}).get("algo", STEPS[step].default)


def stem_tag(song_dir: Path) -> str:
    """File tag of the current stems (and of the drum transcription made from them)."""
    return STEPS["stems"].algos[algo(song_dir, "stems")].tag


def status(song_dir: Path) -> dict[str, dict]:
    """Per step: state "done" | "stale" (an input changed since) | "missing" | "off" (drums turned off) | "skip" (no
    drums found, so nothing to do), plus algo."""
    d = load(song_dir)
    on = {"drums": d.get("settings", {}).get("drums", True)}
    out = {}
    no_hits = False
    if "drums" in d["steps"]:
        p = song_dir / f"transcription.{STEPS['stems'].algos[d['steps'].get('stems', {}).get('algo', STEPS['stems'].default)].tag}.json"
        no_hits = p.exists() and _tr_facts(p)[0] == 0
    for s in ORDER:
        st = STEPS[s]
        rec = d["steps"].get(s)
        if st.part and not on.get(st.part, True):
            state = "off"
        elif st.needs_hits and no_hits and out.get("drums", {}).get("state") == "done":
            state = "skip"  # no drums found: nothing to separate or label
        elif rec is None:
            state = "missing"
        elif any(d["steps"].get(dep, {}).get("done") != rec.get("inputs", {}).get(dep) or out[dep]["state"] == "stale"
                 for dep in st.deps):
            state = "stale"  # an input finished again since, or is itself out of date (ORDER is topological)
        else:
            state = "done"
        out[s] = {"state": state, "algo": (rec or {}).get("algo", st.default), "done": (rec or {}).get("done")}
    return out


def ready(song_dir: Path, step: str) -> bool:
    """All inputs of the step are done and current."""
    st = status(song_dir)
    return all(st[dep]["state"] == "done" for dep in STEPS[step].deps)


def record(song_dir: Path, step: str, algo_id: str) -> None:
    """The step just finished with this algorithm: its result is current for the inputs as they are now."""
    with _locked(song_dir):
        d = _read(song_dir) or _legacy(song_dir)
        d["steps"][step] = {"algo": algo_id, "done": round(time.time(), 3),
                            "inputs": {dep: d["steps"].get(dep, {}).get("done") for dep in STEPS[step].deps}}
        _write(song_dir, d)


# ------------------------------------------------------------------ running a step


def _mix(song_dir: Path) -> Path:
    from .song import mix_path

    return mix_path(song_dir)


def _run_beats(song_dir: Path, algo_id: str) -> None:
    from .tempo import BEATS_JSON, save_beats

    audio = _mix(song_dir)
    if algo_id.startswith("beat_this"):
        from .beats import track_beats

        beats, downbeats = track_beats(audio, "final2" if algo_id == "beat_this_final2" else "final0")
    else:
        import librosa

        y, sr = librosa.load(audio, sr=22050, mono=True)
        _, frames = librosa.beat.beat_track(y=y, sr=sr, hop_length=256, units="frames")
        beats, downbeats = librosa.frames_to_time(frames, sr=sr, hop_length=256).tolist(), []
    save_beats(song_dir / BEATS_JSON, beats, downbeats)
    print(f"{len(beats)} beats, {len(downbeats)} downbeats")


def _run_stems(song_dir: Path, algo_id: str) -> None:
    from .separate import separate_drums

    a = STEPS["stems"].algos[algo_id]
    model = "BS-Roformer-SW.ckpt" if algo_id == "bs_roformer_sw" else algo_id
    out = song_dir / f"drums.{a.tag}.wav"
    out.unlink(missing_ok=True)  # a re-run separates again
    separate_drums(_mix(song_dir), out, model)
    # the previous algorithm's stems are a cache of a result that is no longer used: free the disk
    for other in STEPS["stems"].algos.values():
        if other.tag != a.tag:
            (song_dir / f"drums.{other.tag}.wav").unlink(missing_ok=True)
            shutil.rmtree(song_dir / f"stems.{other.tag}", ignore_errors=True)


def _run_drums(song_dir: Path, algo_id: str) -> None:
    from ..parts.drums.events import Transcription
    from .tempo import load_beats
    from ..parts.drums.transcribe import activations, pick_hits

    tag = stem_tag(song_dir)
    hits = pick_hits(activations(song_dir / f"drums.{tag}.wav"))
    beats, downbeats = load_beats(song_dir) or ([], [])
    Transcription(str(_mix(song_dir)), hits, beats, downbeats).save(song_dir / f"transcription.{tag}.json")
    print(f"{len(hits)} hits")
    if not hits:
        print("[warn] 没有识别到鼓：不生成鼓谱（音频和分轨照常可用）", flush=True)


def _run_drumsep(song_dir: Path, algo_id: str) -> None:
    from ..parts.drums.substems import split_drums

    split_drums(song_dir / f"drums.{stem_tag(song_dir)}.wav", song_dir / "drumsep", force=True)


def _run_fine(song_dir: Path, algo_id: str) -> None:
    from ..parts.drums.events import Transcription
    from ..parts.drums.substems import split_drums
    from ..parts.drums.timbre.fine import MODEL_PATH, label_hits

    p = song_dir / f"transcription.{stem_tag(song_dir)}.json"
    tr = Transcription.load(p)
    for h in tr.hits:
        h.fine = None
    if not MODEL_PATH.exists():
        print(f"[warn] 没有镲片 / 嗵鼓细分模型（{MODEL_PATH}），这首歌只有粗分类", flush=True)
    elif tr.hits:
        label_hits(tr, split_drums(song_dir / f"drums.{stem_tag(song_dir)}.wav", song_dir / "drumsep"))
    tr.save(p)


RUN = {"beats": _run_beats, "stems": _run_stems, "drums": _run_drums, "drumsep": _run_drumsep, "fine": _run_fine}


def run(song_dir: Path, step: str, algo_id: str | None = None) -> None:
    """Run one step and record it. Its inputs must be current (ready())."""
    algo_id = algo_id or STEPS[step].default
    if algo_id not in STEPS[step].algos:
        raise ValueError(f"unknown algorithm {algo_id} for {step}")
    if not ready(song_dir, step):
        raise RuntimeError(f"{step}: inputs not ready")
    RUN[step](song_dir, algo_id)
    record(song_dir, step, algo_id)


def catalog() -> list[dict]:
    """Steps and algorithms for the viewer."""
    return [{"id": s.id, "name": s.name, "desc": s.desc, "deps": s.deps, "lane": s.lane, "part": s.part,
             "default": s.default, "algos": [{"id": a.id, "name": a.name, "note": a.note, "rate": a.rate,
                                               "local": a.local()} for a in s.algos.values()]} for s in STEPS.values()]


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m drumscribe.core.steps")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("step", choices=ORDER)
    r.add_argument("song_dir", type=Path)
    r.add_argument("--algo")
    args = ap.parse_args()
    name = STEPS[args.step].name
    print(f"[step] {args.step}", flush=True)
    try:
        run(args.song_dir, args.step, args.algo)
    except KeyboardInterrupt:
        raise
    except Exception as e:  # one readable line for the library page; the traceback stays in the task's output
        import traceback

        traceback.print_exc()
        msg = str(e)[:200]
        if "download" in msg.lower() or "urlopen" in msg.lower() or "Could not load the checkpoint" in msg:
            msg = f"模型下载失败（需要联网）：{msg}"
        print(f"[error] {name}失败：{type(e).__name__}: {msg}", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
