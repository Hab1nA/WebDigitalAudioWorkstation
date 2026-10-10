import sys, time
from pathlib import Path
from audio_separator.separator import Separator
for d in sys.argv[1:]:
    d = Path(d); out = d / "drumsep"
    if out.exists() and len(list(out.glob("*.wav"))) >= 6: print("skip", d); continue
    t = time.time()
    sep = Separator(output_dir=str(out), model_file_dir=str(Path.home()/".cache/audio-separator"), output_format="WAV")
    sep.load_model(model_filename="MDX23C-DrumSep-aufr33-jarredou.ckpt")
    print(d.name, sep.separate(str(d / "drums.BS-Roformer-SW.wav")), f"{time.time()-t:.0f}s", flush=True)
