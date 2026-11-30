"""MusicXML helpers for band parts (ui/band.py): read a score, write its repeats out, measure it, pick one part.

A band member's score (Guitar Pro / MuseScore / MusicXML, converted to MusicXML) is shown in the follow view
(ui/static/follow.js) against the song's timeline. The timeline is linear, so the score is too: repeats, voltas and
D.C. / D.S. / Coda / Fine jumps are written out in playing order ("unrolled"), measure k of the result being the k-th
bar played. The structure (barlines, jumps, lengths) is read from the first part; every part is rebuilt in that order.
"""

from __future__ import annotations

import copy
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

MAX_MEASURES = 4000  # a malformed repeat structure must not loop forever
# Guitar Pro writes a bass note's slap / pop as a processing instruction, which the parser drops: kept as an element
# of its own (read by mark_tab_techniques)
_GP_ATTACK = re.compile(rb'<\?GP\s*<root>\s*<bass-attack type="(slap|pop)"\s*/>\s*</root>\s*\?>')


def read(path: Path) -> ET.Element:
    """The <score-partwise> root of a .musicxml / .xml / compressed .mxl file."""
    if path.suffix.lower() == ".mxl":
        with zipfile.ZipFile(path) as z:
            root = None
            if "META-INF/container.xml" in z.namelist():
                c = ET.fromstring(z.read("META-INF/container.xml"))
                rf = c.find(".//{*}rootfile")
                root = rf.get("full-path") if rf is not None else None
            if not root:
                root = next(n for n in z.namelist() if n.lower().endswith((".musicxml", ".xml")) and not n.startswith("META-INF"))
            data = z.read(root)
    else:
        data = path.read_bytes()
    el = ET.fromstring(_GP_ATTACK.sub(rb'<bass-attack type="\1"/>', data))
    if el.tag.endswith("score-timewise"):
        raise ValueError("只支持 partwise 的 MusicXML（MuseScore、Guitar Pro 导出的都是）")
    if not el.tag.endswith("score-partwise"):
        raise ValueError("不是 MusicXML 文件")
    return el


def write(root: ET.Element, path: Path) -> None:
    path.write_bytes(b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8"))


def part_list(root: ET.Element) -> list[dict]:
    """[{id, name}] of the score's parts, in score order."""
    out = []
    for sp in root.iter("score-part"):
        name = (sp.findtext("part-name") or "").strip() or (sp.findtext("part-abbreviation") or "").strip()
        out.append({"id": sp.get("id"), "name": name or sp.get("id")})
    return out


def only_part(root: ET.Element, part_id: str) -> ET.Element:
    """A copy of the score with just one part (and none of the part groups)."""
    r = copy.deepcopy(root)
    pl = r.find("part-list")
    if pl is not None:
        for el in list(pl):
            if el.tag == "part-group" or (el.tag == "score-part" and el.get("id") != part_id):
                pl.remove(el)
    for p in r.findall("part"):
        if p.get("id") != part_id:
            r.remove(p)
    if r.find("part") is None:
        raise KeyError(part_id)
    return r


# ------------------------------------------------------------------ structure of one measure


@dataclass
class Measure:
    length: float = 0.0  # quarter notes, from the notes in it (the longest voice)
    time_q: float = 4.0  # the time signature in force, in quarter notes per bar
    implicit: bool = False  # MusicXML's implicit="yes": a pickup / an incomplete bar not counted
    forward: bool = False  # a forward repeat at its start
    backward: int = 0  # a backward repeat at its end: how many times the section is played (0: none)
    volta: frozenset[int] | None = None  # the endings it belongs to (1., 2. ...)
    volta_group: int = -1
    segno: bool = False
    coda: bool = False  # the coda (the jump's target)
    tocoda: bool = False  # "To Coda": after a D.C. / D.S. jump, go to the coda at the end of this bar
    dacapo: bool = False
    dalsegno: bool = False
    fine: bool = False
    words: list[str] = field(default_factory=list)


def _int(s: str | None, default: int) -> int:
    try:
        return int(float(s)) if s is not None else default
    except ValueError:
        return default


def measures(part: ET.Element) -> list[Measure]:
    """The structure of every measure of a part (lengths from its notes; repeats, endings and jumps)."""
    out: list[Measure] = []
    divisions, time_q = 1, 4.0
    volta: frozenset[int] | None = None
    group, in_group = -1, False
    for m in part.findall("measure"):
        info = Measure(implicit=m.get("implicit") == "yes")
        for a in m.findall("attributes"):
            divisions = _int(a.findtext("divisions"), divisions) or divisions
            t = a.find("time")
            if t is not None and t.findtext("beats") and t.findtext("beat-type"):
                try:
                    beats = sum(float(x) for x in t.findtext("beats").split("+"))
                    time_q = beats * 4 / float(t.findtext("beat-type"))
                except ValueError:
                    pass
        info.time_q = time_q
        # length: walk the voices (backup / forward move the cursor; chord notes do not advance it)
        pos = longest = 0
        for el in m:
            if el.tag == "note":
                if el.find("chord") is not None or el.find("grace") is not None:
                    continue
                pos += _int(el.findtext("duration"), 0)
            elif el.tag == "backup":
                pos -= _int(el.findtext("duration"), 0)
            elif el.tag == "forward":
                pos += _int(el.findtext("duration"), 0)
            longest = max(longest, pos)
        info.length = longest / divisions if longest else time_q
        # barlines: repeats and endings
        starts_volta = None
        stops_volta = False
        for b in m.findall("barline"):
            r = b.find("repeat")
            if r is not None:
                if r.get("direction") == "forward":
                    info.forward = True
                elif r.get("direction") == "backward":
                    info.backward = max(2, _int(r.get("times"), 2))
            e = b.find("ending")
            if e is not None:
                kind = e.get("type")
                if kind == "start":
                    nums = frozenset(int(x) for x in re.findall(r"\d+", e.get("number") or "1")) or frozenset({1})
                    starts_volta = nums
                elif kind in ("stop", "discontinue"):
                    stops_volta = True
        if starts_volta is not None:
            if not in_group:
                group += 1
                in_group = True
            volta = starts_volta
        info.volta = volta
        info.volta_group = group if volta is not None else -1
        if volta is None:
            in_group = False
        if stops_volta:
            volta = None
        # jumps: <sound> attributes (what MuseScore / Guitar Pro export), else the marks' own glyphs and words
        for s in m.iter("sound"):
            info.segno |= s.get("segno") is not None
            info.coda |= s.get("coda") is not None
            info.tocoda |= s.get("tocoda") is not None
            info.dacapo |= s.get("dacapo") == "yes"
            info.dalsegno |= s.get("dalsegno") is not None
            info.fine |= s.get("fine") is not None
        info.words = [w.text.strip() for w in m.iter("words") if w.text and w.text.strip()]
        text = " ".join(info.words).lower()
        has_sound = any(s.attrib.keys() & {"segno", "coda", "tocoda", "dacapo", "dalsegno", "fine"} for s in m.iter("sound"))
        if not has_sound:
            if re.search(r"\bto\s+coda\b", text):
                info.tocoda = True
            elif any(True for _ in m.iter("coda")):
                info.coda = True
            if any(True for _ in m.iter("segno")):
                info.segno = True
            if re.search(r"\bd\.?\s*c\.?(\s|$)|da\s+capo", text):
                info.dacapo = True
            if re.search(r"\bd\.?\s*s\.?(\s|$)|dal\s+segno", text):
                info.dalsegno = True
            if re.search(r"\bfine\b", text):
                info.fine = True
        out.append(info)
    return out


def play_order(ms: list[Measure]) -> list[int]:
    """The measures in the order they are played. Repeats are played their number of times, each ending on its
    pass; after a D.C. / D.S. jump repeats are not taken again (the common convention, MuseScore's default) and
    the last ending of each group is played; To Coda and Fine apply only after the jump."""
    n = len(ms)
    if not n:
        return []
    group_last = {}
    for m in ms:
        if m.volta is not None:
            group_last[m.volta_group] = max(group_last.get(m.volta_group, 0), max(m.volta))
    segno = next((i for i, m in enumerate(ms) if m.segno), 0)
    order: list[int] = []
    i, rep_start, pass_no, jumped, by_repeat = 0, 0, 1, False, False
    counts: dict[int, int] = {}
    prev_volta = False
    while i < n and len(order) < MAX_MEASURES:
        m = ms[i]
        if m.forward and not by_repeat:
            rep_start, pass_no = i, 1
        by_repeat = False
        if m.volta is not None:
            take = group_last[m.volta_group] in m.volta if jumped else pass_no in m.volta
            if not take:
                i += 1
                continue
        elif prev_volta:
            pass_no = 1  # past the endings: a new section
        prev_volta = m.volta is not None
        order.append(i)
        if jumped and m.fine:
            break
        if jumped and m.tocoda:
            coda = next((k for k in range(i + 1, n) if ms[k].coda), None)
            if coda is not None:
                i = coda
                continue
        if m.backward and not jumped:
            counts[i] = counts.get(i, 0) + 1
            if counts[i] < m.backward:
                pass_no += 1
                i, by_repeat, prev_volta = rep_start, True, False
                continue
            counts[i] = 0
            rep_start = i + 1
            if i + 1 < n and ms[i + 1].volta is None:
                pass_no = 1
        if (m.dacapo or m.dalsegno) and not jumped:
            jumped = True
            i = 0 if m.dacapo else segno
            rep_start, pass_no, prev_volta = i, 1, False
            continue
        i += 1
    return order


# ------------------------------------------------------------------ unroll


_JUMP_ATTRS = ("segno", "coda", "tocoda", "dacapo", "dalsegno", "fine")


def _attrs_state(part: ET.Element) -> list[dict[str, ET.Element]]:
    """Per measure: the key / time / clef elements in force at its start (after its own <attributes>)."""
    state: dict[str, ET.Element] = {}
    out = []
    for m in part.findall("measure"):
        for a in m.findall("attributes"):
            for tag in ("key", "time", "clef", "staves", "staff-details", "transpose"):
                for el in a.findall(tag):
                    k = tag if tag not in ("clef", "staff-details") else f"{tag}:{el.get('number', '1')}"
                    state[k] = el
        out.append(dict(state))
    return out


_JUMP_WORDS = re.compile(r"^\s*(d\.?\s*[cs]\.?|da\s+capo|dal\s+segno|to\s+coda|fine)\b", re.I)


def _is_jump_mark(direction: ET.Element) -> bool:
    """A direction that is only a jump mark: segno / coda glyphs or jump words, and nothing else (no rehearsal mark,
    tempo, dynamics)."""
    kinds = [el for dt in direction.findall("direction-type") for el in dt]
    if not kinds:
        return False
    for el in kinds:
        if el.tag in ("segno", "coda"):
            continue
        if el.tag == "words" and el.text and _JUMP_WORDS.match(el.text):
            continue
        return False
    return True


def _measure_shape(part: ET.Element) -> list[tuple[int, int, float]]:
    """Per measure: (divisions, staves, bar length in quarters from the time signature) in force in it."""
    divisions, staves, time_q, out = 1, 1, 4.0, []
    for m in part.findall("measure"):
        for a in m.findall("attributes"):
            divisions = _int(a.findtext("divisions"), divisions) or divisions
            staves = _int(a.findtext("staves"), staves) or staves
            t = a.find("time")
            if t is not None and t.findtext("beats") and t.findtext("beat-type"):
                try:
                    time_q = sum(float(x) for x in t.findtext("beats").split("+")) * 4 / float(t.findtext("beat-type"))
                except ValueError:
                    pass
        out.append((divisions, staves, time_q))
    return out


def _fill_empty(m: ET.Element, divisions: int, staves: int, time_q: float) -> None:
    """A bar with no notes at all (Guitar Pro exports write silent bars this way) gets a whole-bar rest on each
    staff. Verovio gives an empty bar no length, so every bar after it would be placed too early in time."""
    dur = str(max(1, round(time_q * divisions)))
    for k in range(1, staves + 1):
        if k > 1:
            b = ET.SubElement(m, "backup")
            ET.SubElement(b, "duration").text = dur
        n = ET.SubElement(m, "note")
        ET.SubElement(n, "rest", measure="yes")
        ET.SubElement(n, "duration").text = dur
        ET.SubElement(n, "voice").text = str(1 + 4 * (k - 1))
        if staves > 1:
            ET.SubElement(n, "staff").text = str(k)


def unroll(root: ET.Element) -> tuple[ET.Element, list[Measure], list[int]]:
    """The score written out in playing order: (new root, the measures' structure in the new order, the source
    measure index of each). Repeat barlines, endings and jump marks are taken off the copies (the bars are written
    out); a bar that follows a jump gets the key / time / clef in force where it came from, if they differ."""
    parts = root.findall("part")
    if not parts:
        raise ValueError("谱里没有声部")
    ms = measures(parts[0])
    order = play_order(ms)
    starts_short = pickup([ms[i] for i in order])
    r = copy.deepcopy(root)
    for src, dst in zip(parts, r.findall("part")):
        src_ms = src.findall("measure")
        states = _attrs_state(src)
        shape = _measure_shape(src)
        for old in dst.findall("measure"):
            dst.remove(old)
        prev = None
        for k, i in enumerate(order):
            if i >= len(src_ms):
                continue
            m = copy.deepcopy(src_ms[i])
            m.set("number", str(k + (0 if starts_short else 1)))  # a pickup is bar 0
            if k > 0:
                m.attrib.pop("implicit", None)
            for b in list(m.findall("barline")):
                for el in list(b):
                    if el.tag in ("repeat", "ending"):
                        b.remove(el)
                if not [el for el in b if el.tag != "bar-style"]:
                    m.remove(b)
            for s in m.iter("sound"):
                for a in _JUMP_ATTRS:
                    s.attrib.pop(a, None)
            # the jump marks themselves (segno, coda, "D.S. al Coda", "To Coda", "Fine"): already played out
            for d in list(m.findall("direction")):
                if _is_jump_mark(d):
                    m.remove(d)
            # a bar reached by a jump: restate what changed (key / time / clef) since the previous bar played
            if prev is not None and i != prev + 1:
                want, had = states[i], states[prev]
                own = {el.tag for a in m.findall("attributes") for el in a}
                missing = [el for key, el in want.items() if had.get(key) is not el and key.split(":")[0] not in own]
                if missing:
                    a = ET.Element("attributes")
                    order_tags = ["key", "time", "staves", "clef", "staff-details", "transpose"]
                    for el in sorted(missing, key=lambda e: order_tags.index(e.tag)):
                        a.append(copy.deepcopy(el))
                    m.insert(0, a)
            if m.find("note") is None:  # an empty bar: a bar's rest on every staff (see _fill_empty)
                _fill_empty(m, *shape[i])
            dst.append(m)
            prev = i
    return r, [ms[i] for i in order], order


def pickup(ms: list[Measure]) -> bool:
    """Does the (unrolled) score start with a pickup bar: implicit, or shorter than its time signature?"""
    return bool(ms) and len(ms) > 1 and (ms[0].implicit or ms[0].length < ms[0].time_q - 1e-6)


# ------------------------------------------------------------------ tidying an export
# What Guitar Pro (and other tab software) writes that reads badly as a part to play from. Each pass changes the
# score in place and returns how many things it took out, for the import's record (core/sources.py).


def tidy_dynamics(root: ET.Element) -> int:
    """Dynamics as Guitar Pro exports write them: "mf" in every bar, or each note's velocity as a mark of its own
    (ff, mf, ff … several per bar). A part with more marks than bars: they are the export's, all dropped. Otherwise
    a mark the same as the one before it in the part is dropped, and the rest kept. A direction that holds more than
    the dynamic (a "cresc." beside it) is always kept."""
    removed = 0
    for part in root.findall("part"):
        bars = part.findall("measure")
        every = sum(1 for _ in part.iter("dynamics")) > len(bars)
        last = None
        for m in bars:
            for d in list(m.findall("direction")):
                kinds = d.findall("direction-type")
                if every:
                    first = kinds[0] if kinds and len(d) and d[0] is kinds[0] else None
                    if first is not None and len(first) and first[0].tag == "dynamics" and len(kinds) == 1:
                        m.remove(d)
                        removed += 1
                    continue
                dyn = next(d.iter("dynamics"), None)
                if dyn is None or not len(dyn):
                    continue
                mark = dyn[0].tag
                if mark == last and len(kinds) == 1:
                    m.remove(d)
                    removed += 1
                else:
                    last = mark
    return removed


def drop_tab_slurs(root: ET.Element) -> int:
    """Slurs on a tablature staff (hammer-ons, pull-offs: Guitar Pro exports put them on both staves of a part
    written twice). The engraver routes them around the tab's rhythm stems, so they come out as tall arches (over
    nothing, where the score views hide the stems under a notation staff); the score views draw the tab's own arc
    and H / P instead (mark_tab_techniques). A notation staff keeps its slurs."""
    removed = 0
    for part in root.findall("part"):
        signs = [(c.get("number") or "1", c.findtext("sign") or "") for c in part.iter("clef")]
        tab = {n for n, s in signs if s == "TAB"}
        if not tab:
            continue
        for note in part.iter("note"):
            if (note.findtext("staff") or "1") not in tab:
                continue
            for holder in note.iter():
                for s in holder.findall("slur"):
                    holder.remove(s)
                    removed += 1
    return removed


def drop_chord_beams(root: ET.Element) -> int:
    """Beams on the other notes of a chord (Guitar Pro exports repeat the chord's first note's <beam> on every note
    of it). MusicXML reads a chord's beam from its first note; Verovio takes each repeated "begin" as a beam of its
    own and loses count of the bar's time (a guitar part's bars of beamed chords came out 1.5 quarters long, so the
    follow view's cursor ran ahead of the music)."""
    removed = 0
    for note in root.iter("note"):
        if note.find("chord") is None:
            continue
        for b in note.findall("beam"):
            note.remove(b)
            removed += 1
    return removed


_SLIDE_IN_OUT = {"scoop": "su", "plop": "sd", "doit": "ou", "falloff": "od"}


def _midi(note: ET.Element) -> int | None:
    p = note.find("pitch")
    if p is None or p.findtext("step") not in _STEP:
        return None
    return 12 * _int(p.findtext("octave"), 4) + _STEP[p.findtext("step")] + _int(p.findtext("alter"), 0)


def mark_tab_techniques(root: ET.Element) -> dict:
    """A bass / guitar part with a tablature staff, marked up for the score views as a player reads Guitar Pro's
    tab. Verovio draws none of this on a tab staff, so each note that needs a mark gets an id naming it, and the
    views draw it onto the engraving (ui/static/core/engrave.js drawTabMarks). An id is "tab-<n>" (tab staff) or
    "nt-<n>" (notation), then ".token"s:
      x          dead note (Guitar Pro: <play><mute>straight</mute>, or an x notehead): an X for the fret
      th / tp    a tied note's continuation: no number in its bar, "(n)" when it starts a bar or has a mark of
                 its own (a slide out of it)
      su / sd    slide into the note from below / above (scoop / plop); ou / od: out of it, up / down (doit / falloff)
      aS / aP    slap / pop, above the tab staff
      lH<k> / lP<k> / lG<k>  hammer-on / pull-off / legato slide to note "tab-<k>"
    Dead notes also get an x notehead on the notation staff, and in a part written both ways the tab staff's tie
    arcs go (the notation shows the tie; the tab shows the number once). Returns counts of what was marked."""
    counts: dict[str, int] = {}
    tokens: dict[int, list[str]] = {}  # id(note) -> its tokens
    nums: dict[int, int] = {}  # id(note) -> its number
    notes_: list[ET.Element] = []  # the notes numbered, in order

    def num(n: ET.Element) -> int:
        if id(n) not in nums:
            nums[id(n)] = len(nums) + 1
            notes_.append(n)
        return nums[id(n)]

    def add(n: ET.Element, tok: str) -> None:
        num(n)
        tokens.setdefault(id(n), []).append(tok)
        key = tok[:2] if tok[0] == "l" else tok
        counts[key] = counts.get(key, 0) + 1

    for part in root.findall("part"):
        signs = [(c.get("number") or "1", c.findtext("sign") or "") for c in part.iter("clef")]
        tab = {n for n, s in signs if s == "TAB"}
        if not tab:
            continue
        both = any(s and s != "TAB" for _, s in signs)
        first_note = len(notes_)
        open_legato: dict[tuple, ET.Element] = {}  # (staff, kind, number) -> the start note waiting for its stop
        for m in part.findall("measure"):
            first: dict[str, bool] = {}  # staff -> is the note being read on the bar's first onset on that staff
            for n in m.findall("note"):
                staff = n.findtext("staff") or "1"
                if n.find("grace") is not None:
                    continue
                if n.find("chord") is None:
                    first[staff] = staff not in first
                at_start = first.get(staff, True)
                if n.find("rest") is not None:
                    continue
                on_tab = staff in tab
                dead = (n.findtext("play/mute") or "").strip() == "straight" or (n.findtext("notehead") or "") == "x"
                if dead:
                    if on_tab:
                        add(n, "x")
                    else:
                        nh = n.find("notehead")
                        if nh is None:
                            nh = ET.Element("notehead")
                            after = n.find("stem") if n.find("stem") is not None else n.find("type")
                            n.insert(list(n).index(after) + 1 if after is not None else len(n), nh)
                        if nh.text != "x":
                            nh.text = "x"
                            counts["x_head"] = counts.get("x_head", 0) + 1
                for art in n.findall("notations/articulations"):
                    for a in list(art):
                        if a.tag in _SLIDE_IN_OUT:
                            add(n, _SLIDE_IN_OUT[a.tag])
                            if on_tab:
                                art.remove(a)  # Verovio cannot put articulations on a tab note ("Adding 'artic' to a 'tabGrp'")
                for nt in n.findall("notations"):
                    for b in nt.findall("bass-attack"):
                        if on_tab:
                            add(n, "aS" if b.get("type") == "slap" else "aP")
                        nt.remove(b)
                if not on_tab:
                    continue
                if any(t.get("type") == "stop" for t in n.findall("tie")):
                    add(n, "tp" if at_start else "th")
                if both:
                    for nt in n.findall("notations"):
                        for t in nt.findall("tied"):
                            nt.remove(t)
                # legato: hammer-on / pull-off (Guitar Pro writes both as hammer-on "H") and slides between two notes
                marks = [(t, "h") for t in n.findall("notations/technical/hammer-on")] + \
                        [(t, "h") for t in n.findall("notations/technical/pull-off")] + \
                        [(t, "g") for t in n.findall("notations/slide")] + [(t, "g") for t in n.findall("notations/glissando")]
                for t, kind in sorted(marks, key=lambda tk: tk[0].get("type") != "stop"):  # a chain's middle note: stop first
                    k = (staff, kind, t.get("number") or "1")
                    if t.get("type") == "stop" and k in open_legato:
                        a = open_legato.pop(k)
                        if kind == "g":
                            letter = "G"
                        else:
                            pa, pb = _midi(a), _midi(n)
                            letter = "P" if pa is not None and pb is not None and pb < pa else "H"
                        add(a, f"l{letter}{num(n)}")
                    elif t.get("type") == "start":
                        open_legato[k] = n
        for n in notes_[first_note:]:
            toks = tokens.get(id(n), [])
            if "th" in toks and len(toks) > 1:  # a tied note with a mark of its own (a slide out of it): "(n)", as Guitar Pro
                toks[toks.index("th")] = "tp"
                counts["th"] -= 1
                counts["tp"] = counts.get("tp", 0) + 1
            prefix = "tab" if (n.findtext("staff") or "1") in tab else "nt"
            n.set("id", ".".join([f"{prefix}-{nums[id(n)]}", *toks]))
    return counts


_CHORD_NAME = re.compile(r"[A-G][#b♯♭]?(maj|min|dim|aug|sus|add|m|M)?\d*(\([^)]*\))?(/[A-G][#b♯♭]?)?")


def drop_chord_symbols(root: ET.Element) -> int:
    """Chord symbols: <harmony> elements, and directions that are only a chord name written as text ("F#", "Bbm7",
    "G/B"). For a player who reads the notes and finds them clutter (asked for per score: sources.py "drop_chords")."""
    removed = 0
    for parent in root.iter("measure"):
        for el in list(parent):
            if el.tag == "harmony":
                parent.remove(el)
                removed += 1
            elif el.tag == "direction":
                kinds = el.findall("direction-type")
                texts = [w.text or "" for k in kinds for w in k]
                if (len(kinds) == 1 and len(kinds[0]) and all(w.tag == "words" for w in kinds[0])
                        and all(_CHORD_NAME.fullmatch(t.strip()) for t in texts)):
                    parent.remove(el)
                    removed += 1
    return removed


# ------------------------------------------------------------------ the notes of a part

_STEP = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def notes(part: ET.Element) -> list[list[float]]:
    """[[start, length, MIDI pitch]] of a part's pitched notes, in quarter notes from its first bar line, sounding
    pitch, tied notes as one. What a track shows of a score it cannot edit (its lane in the arrange view). A part
    written as notation and tablature together is read from the notation; grace notes and unpitched notes are left
    out."""
    signs = [(c.get("number") or "1", c.findtext("sign") or "") for c in part.iter("clef")]
    tab = {n for n, s in signs if s == "TAB"}
    if not any(s and s != "TAB" for _, s in signs):
        tab = set()  # tablature only: its notes are all there is
    out: list[list[float]] = []
    open_: dict[int, list[float]] = {}  # pitch -> the note a tie may continue
    divisions, time_q, shift, q0 = 1, 4.0, 0, 0.0
    for m in part.findall("measure"):
        pos = longest = start = 0
        for el in m:
            if el.tag == "attributes":
                divisions = _int(el.findtext("divisions"), divisions) or divisions
                t = el.find("time")
                if t is not None and t.findtext("beats") and t.findtext("beat-type"):
                    try:
                        time_q = sum(float(x) for x in t.findtext("beats").split("+")) * 4 / float(t.findtext("beat-type"))
                    except ValueError:
                        pass
                tr = el.find("transpose")
                if tr is not None:
                    shift = _int(tr.findtext("chromatic"), 0) + 12 * _int(tr.findtext("octave-change"), 0)
            elif el.tag == "backup":
                pos -= _int(el.findtext("duration"), 0)
            elif el.tag == "forward":
                pos += _int(el.findtext("duration"), 0)
            elif el.tag == "note":
                if el.find("grace") is not None:
                    continue
                dur = _int(el.findtext("duration"), 0)
                if el.find("chord") is None:
                    start = pos
                    pos += dur
                p = el.find("pitch")
                if p is not None and (el.findtext("staff") or "1") not in tab and p.findtext("step") in _STEP:
                    midi = 12 * (_int(p.findtext("octave"), 4) + 1) + _STEP[p.findtext("step")] + _int(p.findtext("alter"), 0) + shift
                    a, n = q0 + start / divisions, dur / divisions
                    ties = {t.get("type") for t in el.findall("tie")}
                    held = open_.get(midi)
                    if "stop" in ties and held is not None and abs(held[0] + held[1] - a) < 1e-3:
                        held[1] = round(held[1] + n, 4)
                    else:
                        held = [round(a, 4), round(n, 4), midi]
                        out.append(held)
                    if "start" in ties:
                        open_[midi] = held
                    else:
                        open_.pop(midi, None)
            longest = max(longest, pos)
        q0 += longest / divisions if longest else time_q
    out.sort(key=lambda x: (x[0], x[2]))
    return out
