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

import { drumPart } from "../drums/part.js";

export const PARTS = [drumPart];
