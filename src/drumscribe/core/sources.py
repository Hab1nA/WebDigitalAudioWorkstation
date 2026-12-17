"""Score sources: a notation file (Guitar Pro / MuseScore / MusicXML) imported into a song. A source is the file and
what was made of it, not a track: its parts are put on the song's tracks (core/tracks.py), and a part on no track is
still a score that can be shown.

    work/<song>/sources/<sid>/source.<ext>     the uploaded file, as it was
                             /score.musicxml   converted (MuseScore CLI for .gp* / .msc*), repeats as written
                             /linear.musicxml  what is shown: repeats, endings and jumps written out in playing order,
                                               the export's clutter tidied away (core/musicxml.py)
                             /notes.json       each part's notes, for its track's lane
                             /meta.json        name, parts, measure lengths, where it sits on the song's bars, and
                                               "steps": what the import did to the file, in order; "drop_chords":
                                               its chord symbols left out (asked for per score)

Sources imported before there were tracks are in work/<song>/band/<sid>/, read where they are.

A file may hold several parts (a Guitar Pro file usually has the whole band). The song's timeline is linear, so the
score is too. Alignment is bar by bar: "align" is a list of anchors {"measure": m, "bar": b}, the score's full measure
m (0: its first full one) being played over song bar b (an index into the song's bars); measures after an anchor
follow bar by bar until the next one. One anchor is the usual case (the score starts on that bar); more say where the
recording and the score part ways (bars the recording leaves out get no time: the cursor skips them). Inside a bar,
quarter notes map linearly onto the song's beats: the song's tempo map drives the cursor and the score's own tempo
marks are ignored, so a song that speeds up or slows down still lines up.
"""

from __future__ import annotations

import json
import threading
import shutil
import time
import uuid
from pathlib import Path

from . import musicxml
from .mscore import mscore_export

DIR = "sources"
LEGACY_DIR = "band"  # legacy reference-part folder layout
META = "meta.json"
NOTES = "notes.json"  # {part id: [[start, length, MIDI pitch]]} in quarter notes (musicxml.notes), of linear.musicxml
MUSESCORE_EXT = (".gp", ".gpx", ".gp3", ".gp4", ".gp5", ".gtp", ".mscz", ".mscx")
XML_EXT = (".musicxml", ".xml", ".mxl")
EXT = MUSESCORE_EXT + XML_EXT
ET_ERRORS = (musicxml.ET.ParseError, KeyError, StopIteration)
BUILD = 7  # how linear.musicxml and notes.json are made (build()); a source built by an older version is built again


class NotFound(LookupError):
    """No such source (or part) in the song."""


def _roots(d: Path) -> list[Path]:
    return [d / DIR, d / LEGACY_DIR]


def _meta(f: Path) -> dict:
    return json.loads((f / META).read_text(encoding="utf-8"))


def _save_meta(f: Path, meta: dict) -> None:
    tmp = f / (META + ".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f / META)


def current(f: Path) -> dict:
    """The source's meta, its shown score rebuilt first if an older version made it."""
    meta = _meta(f)
    if meta.get("build") != BUILD:
        if meta.get("build", 0) < 7:
            _reconvert_xml(f)
        meta.update(build(f))
        _save_meta(f, meta)
    return meta


def _reconvert_xml(f: Path) -> None:
    """A MusicXML upload converted before BUILD 7 lost Guitar Pro's slap / pop marks (musicxml.read now keeps
    them): its score.musicxml is made again from the uploaded file."""
    src = next((p for p in f.glob("source.*") if p.suffix.lower() in XML_EXT), None)
    if src is not None:
        try:
            convert(src, f / "score.musicxml")
        except ET_ERRORS + (OSError, ValueError):
            pass


def source_dir(d: Path, sid: str) -> Path:
    if sid and not sid.startswith("_") and "/" not in sid and "\\" not in sid:
        for root in _roots(d):
            if (root / sid / META).exists():
                return root / sid
    raise NotFound(sid)


def sources(d: Path) -> list[dict]:
    """Every source of the song (its meta), oldest import first. One that cannot be read is left out."""
    out = []
    for root in _roots(d):
        if not root.is_dir():
            continue
        for f in sorted(root.iterdir()):
            if f.is_dir() and not f.name.startswith("_") and (f / META).exists():
                try:
                    out.append(current(f))
                except (OSError, ValueError, *ET_ERRORS):
                    continue
    return sorted(out, key=lambda m: m.get("uploaded", 0))


def mtime(d: Path) -> float:
    """Changes whenever a source is imported, removed or its settings change."""
    t = 0.0
    for root in _roots(d):
        if root.is_dir():
            t = max(t, root.stat().st_mtime, *(p.stat().st_mtime for p in root.glob(f"*/{META}")))
    return t


# ------------------------------------------------------------------ alignment


def anchors(meta: dict, default_bar: int) -> list[dict]:
    """The source's anchors, ascending. `default_bar`: where a source that was never placed starts (the song's bar
    numbered 1). Metas from before anchors have "start_bar", one anchor."""
    a = meta.get("align")
    if a:
        return sorted(({"measure": int(x["measure"]), "bar": int(x["bar"])} for x in a), key=lambda x: x["measure"])
    start = meta.get("start_bar")
    return [{"measure": 0, "bar": default_bar if start is None else int(start)}]


def check_anchors(a: list[dict]) -> list[dict]:
    a = sorted(({"measure": int(x["measure"]), "bar": int(x["bar"])} for x in a), key=lambda x: x["measure"])
    if not a:
        raise ValueError("至少要有一个对齐点")
    for x, y in zip(a, a[1:]):
        if y["measure"] <= x["measure"] or y["bar"] <= x["bar"]:
            raise ValueError("对齐点的谱小节和歌曲小节都要一个比一个靠后")
    return a


def knots(measures: list[dict], pickup: bool, align: int | list[dict], bars: list[dict]) -> list[list[float]]:
    """[(quarter, seconds)] points of the score's position against the song's time: quarters ascending, seconds
    never going back.

    measures: [{"length", "time_q"}] of the written-out score, a pickup first if there is one. `align`: the anchors
    (or one bar index: the bar of the first full measure). A pickup is played over the last part of the bar before
    the first full measure's. Bars beyond the song's ends get the edge bars' beat length."""
    if not bars:
        return []
    anchor = [{"measure": 0, "bar": align}] if isinstance(align, int) else align
    beats = [t for b in bars for t in b["beats"]] + [bars[-1]["end"]]
    cum = [0]
    for b in bars:
        cum.append(cum[-1] + len(b["beats"]))
    full = max(len(b["beats"]) for b in bars)
    p0 = (beats[min(len(beats) - 1, full)] - beats[0]) / max(1, min(full, len(beats) - 1))
    p1 = (beats[-1] - beats[max(0, len(beats) - 1 - full)]) / max(1, min(full, len(beats) - 1))

    def beat_time(x: float) -> float:
        if x <= 0:
            return beats[0] + x * p0
        if x >= len(beats) - 1:
            return beats[-1] + (x - (len(beats) - 1)) * p1
        i = int(x)
        return beats[i] + (x - i) * (beats[i + 1] - beats[i])

    def bar_span(j: int) -> tuple[float, int]:  # (first beat index, beats in it)
        if j < 0:
            return cum[0] + j * full, full
        if j >= len(bars):
            return cum[-1] + (j - len(bars)) * full, full
        return cum[j], len(bars[j]["beats"])

    def bar_of(m: int) -> tuple[int, bool]:  # (song bar of full measure m, is it left out of the recording)
        i = max((k for k, x in enumerate(anchor) if x["measure"] <= m), default=0)
        j = anchor[i]["bar"] + m - anchor[i]["measure"]
        if i + 1 < len(anchor) and j >= anchor[i + 1]["bar"]:
            return anchor[i + 1]["bar"], True
        return j, False

    out: list[list[float]] = []
    q = 0.0
    for k, m in enumerate(measures):
        length = max(1e-3, float(m["length"]))
        j, cut = bar_of(k - (1 if pickup else 0))
        b0, n = bar_span(j)
        if cut:  # no time of its own: the cursor is at the next bar played by the time it is over
            a, steps, span = b0, 1, 0
        elif pickup and k == 0:  # the end of the bar before: as many beats as the pickup is long
            frac = min(1.0, length / max(1e-3, float(m["time_q"])))
            a, steps = b0 + n * (1 - frac), max(1, round(n * frac))
            span = (b0 + n) - a
        else:
            a, steps, span = b0, max(1, n), n
        for s in range(steps + 1):
            point = [round(q + length * s / steps, 5), round(beat_time(a + span * s / steps), 5)]
            if out and point[0] <= out[-1][0] + 1e-9:
                # the same place in the score at a later time (bars of the recording the score does not have): the
                # cursor waits on the bar line, then goes on from here
                if point[1] > out[-1][1] + 1e-6:
                    out.append([round(out[-1][0] + 1e-4, 5), point[1]])
                continue
            if out:
                point[1] = max(point[1], out[-1][1])
            out.append(point)
        q += length
    return out


# ------------------------------------------------------------------ import


def convert(src: Path, out: Path) -> str:
    """The file as MusicXML at out (Guitar Pro / MuseScore through the MuseScore CLI). Returns what converted it."""
    if src.suffix.lower() in XML_EXT:
        musicxml.write(musicxml.read(src), out)
        return "musicxml"
    try:
        mscore_export(src, out)
    except FileNotFoundError as e:
        raise ValueError("没找到 MuseScore 4（Guitar Pro / MuseScore 文件要用它转换）：在 MuseScore 里打开后导出成 MusicXML 再导入") from e
    except Exception as e:
        raise ValueError("MuseScore 没能转换这个文件") from e
    return "musescore"


def build(f: Path) -> dict:
    """(Re)make linear.musicxml and the structure in meta.json from score.musicxml. "steps" records what was done to
    the score on the way, in order (the conversion's entry, written at import, is kept)."""
    root = musicxml.read(f / "score.musicxml")
    parts = musicxml.part_list(root)
    if not parts:
        raise ValueError("谱里没有声部")
    empty = sum(1 for m in root.find("part").findall("measure") if m.find("note") is None)
    linear, ms, order = musicxml.unroll(root)
    if not ms:
        raise ValueError("谱里没有小节")
    src_n = len(musicxml.measures(root.find("part")))
    steps = [{"step": "unroll", "from": src_n, "to": len(ms), "changed": order != list(range(src_n))}]
    if empty:
        steps.append({"step": "fill_empty_bars", "bars": empty})
    steps.append({"step": "tidy_dynamics", "removed": musicxml.tidy_dynamics(linear)})
    steps.append({"step": "drop_tab_slurs", "removed": musicxml.drop_tab_slurs(linear)})
    steps.append({"step": "drop_chord_beams", "removed": musicxml.drop_chord_beams(linear)})
    marks = musicxml.mark_tab_techniques(linear)
    if marks:
        steps.append({"step": "mark_tab_techniques", **marks})
    try:
        old = _meta(f)
    except (OSError, ValueError):
        old = {}
    if old.get("drop_chords"):
        steps.append({"step": "drop_chord_symbols", "removed": musicxml.drop_chord_symbols(linear)})
    musicxml.write(linear, f / "linear.musicxml")
    tmp = f / (NOTES + ".tmp")
    tmp.write_text(json.dumps({p.get("id"): musicxml.notes(p) for p in linear.findall("part")}), encoding="utf-8")
    tmp.replace(f / NOTES)
    before = [s for s in old.get("steps", []) if s.get("step") == "convert"]
    return {"build": BUILD, "parts": parts, "measures": [{"length": round(m.length, 4), "time_q": round(m.time_q, 4)} for m in ms],
            "pickup": musicxml.pickup(ms), "source_measures": src_n, "unrolled": order != list(range(src_n)),
            "steps": before + steps}


def import_file(d: Path, upload: Path, name: str) -> dict:
    """`upload` (moved into the song; `name`: the file name as uploaded) as a new source. Raises ValueError with a
    message for the user, leaving nothing."""
    sid = uuid.uuid4().hex[:8]
    root = d / DIR
    f = root / f"_incoming-{sid}"
    f.mkdir(parents=True)
    try:
        src = f / f"source{Path(name).suffix.lower()}"
        shutil.move(str(upload), src)
        by = convert(src, f / "score.musicxml")
        meta = {"id": sid, "file": name, "label": Path(name).stem, "uploaded": time.time(),
                "steps": [{"step": "convert", "by": by}]}
        _save_meta(f, meta)
        meta.update(build(f))
        _save_meta(f, meta)
        f.rename(root / sid)
        return meta
    except ET_ERRORS as e:
        shutil.rmtree(f, ignore_errors=True)
        raise ValueError(f"读不了这个文件：{e}") from e
    except Exception:
        shutil.rmtree(f, ignore_errors=True)
        raise


def set_label(d: Path, sid: str, label: str) -> None:
    f = source_dir(d, sid)
    meta = _meta(f)
    meta["label"] = " ".join(label.split())[:60] or meta["file"]
    _save_meta(f, meta)


def set_drop_chords(d: Path, sid: str, drop: bool) -> dict:
    """Leave the score's chord symbols out of what is shown (musicxml.drop_chord_symbols), or put them back. The
    shown score is made again; the uploaded file is not touched."""
    f = source_dir(d, sid)
    meta = _meta(f)
    meta["drop_chords"] = bool(drop)
    _save_meta(f, meta)
    meta.update(build(f))
    _save_meta(f, meta)
    return meta


def set_align(d: Path, sid: str, align: list[dict]) -> None:
    f = source_dir(d, sid)
    meta = _meta(f)
    meta["align"] = check_anchors(align)
    meta.pop("start_bar", None)
    _save_meta(f, meta)


def delete(d: Path, sid: str) -> None:
    """Moved to _deleted/ beside it (recoverable), as the song's other deletions."""
    f = source_dir(d, sid)
    trash = f.parent / "_deleted"
    trash.mkdir(exist_ok=True)
    shutil.move(str(f), str(trash / f"{sid}@{time.strftime('%Y%m%d-%H%M%S')}"))


_PART_XML: dict[tuple, bytes] = {}  # (linear.musicxml, its mtime and size, part) -> the part's document
_PART_XML_MAX = 64  # parts kept (a guitar part is a few MB; a set list's worth of songs × parts)
_part_xml_lock = threading.Lock()
_part_xml_making: dict[tuple, threading.Lock] = {}  # one lock per part being made


def part_xml(d: Path, sid: str, part: str) -> bytes:
    """One part of the source's shown score, as a MusicXML document. Kept once made: every follow view asks for it on
    each song change, and cutting a part out of a whole Guitar Pro score takes up to a second (more on a small
    server). A rebuilt or re-imported score is a new file (another mtime), so it is made again."""
    f = source_dir(d, sid)
    current(f)
    lin = f / "linear.musicxml"
    st = lin.stat()
    key = (str(lin), st.st_mtime_ns, st.st_size, part)
    with _part_xml_lock:
        hit = _PART_XML.get(key)
        making = _part_xml_making.setdefault(key, threading.Lock())
    if hit is not None:
        return hit
    with making:  # asked for by several at once (the follow views, the room's head start): made once, the rest wait
        with _part_xml_lock:
            hit = _PART_XML.get(key)
        if hit is not None:
            return hit
        try:
            root = musicxml.only_part(musicxml.read(lin), part)
        except KeyError:
            raise NotFound(part) from None
        xml = b'<?xml version="1.0" encoding="UTF-8"?>\n' + musicxml.ET.tostring(root, encoding="utf-8")
        with _part_xml_lock:
            _PART_XML[key] = xml
            while len(_PART_XML) > _PART_XML_MAX:
                old_key = next(iter(_PART_XML))
                _PART_XML.pop(old_key)
                _part_xml_making.pop(old_key, None)
    return xml


def part_notes(d: Path, sid: str, part: str) -> list[list[float]]:
    """[[start, length, MIDI pitch]] of one part, in quarter notes of the shown score (knots() gives their times)."""
    f = source_dir(d, sid)
    current(f)
    try:
        return json.loads((f / NOTES).read_text(encoding="utf-8")).get(part, [])
    except (OSError, ValueError):
        return []
