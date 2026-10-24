// The parts of a song in the workspace: drums today; a bass or guitar part would be another entry. Core modules call
// these hooks, all optional, and never a part's modules directly:
//
//   init()                       once at startup: the part's own controls
//   onLoad()                     a song was loaded (its payload is S.song): fetch the part's extra data
//   arrangeLanes() / editorLanes()   add its tracks to the arrange view / its lanes to the bottom editor
//   afterLanes()                 after all lanes were (re)built
//   channels(channel)            add its mixer channels (channel(id, name, kind, defaults))
//   schedule(s, sB, at)          schedule its sounds for song time [s, sB); at(t) = audio-context time
//   extraBuffers() -> [ids]      audio sources to load with playback although muted (drums: the A/B partner)
//   onKey(e) -> bool             keyboard, before the core's keys: true when handled
//   statusText() -> string       the status line (first part that returns one)
//   beforeEdit() / afterEdit(op) around an op of the song's edit log (core/edits.js)
//   beforePayload() / afterPayload()   around replacing S.song after an edit
//   preset(name)                 a workspace preset was chosen (core/presets.js): open / close the part's panes
//   onScoreNote(t, loc, open)    a notehead was clicked in the score (time, staff position); open: double-click
//
// and, as data:
//   tracks: { stem, children, names, colors }   the instrument stem the part works on and its own sub-tracks (drums:
//                                the kit-piece stems), with their names and colours; the stem comes first in the mix

import { drumPart } from "../drums/part.js";
import { SRC_COLOR, TRACK_NAME, TRACK_TREE } from "./state.js";

export const PARTS = [drumPart];

// the parts' tracks into the track tree: each part's stem a folder of its sub-tracks, the parts' stems first. Called
// once at startup (app.js init), not at import: the modules import each other in a circle, so state.js may not be
// initialized yet while this module loads
export function installPartTracks() {
  const own = PARTS.map((p) => p.tracks?.stem).filter(Boolean);
  TRACK_TREE.mix = [...own, ...TRACK_TREE.mix.filter((s) => !own.includes(s))];
  for (const p of PARTS) {
    if (!p.tracks) continue;
    const { stem, children = [], names = {}, colors = {} } = p.tracks;
    if (children.length) TRACK_TREE[stem] = children;
    Object.assign(TRACK_NAME, names);
    Object.assign(SRC_COLOR, colors);
  }
}
