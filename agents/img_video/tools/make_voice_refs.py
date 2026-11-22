"""Makes the reference recordings for several narrators: one male and one female voice from Kokoro's preset voices (synthetic, so no real person's voice is involved), saved with a manifest.
Chatterbox then speaks every narrator's lines in the timbre of their reference (voice_worker.py -> voices.shot_args).
Run it with the python that has kokoro_onnx and soundfile (runtime/tts/venv, NOT the Chatterbox venv runtime/tts/cb):   ~/RoyVa/runtime/tts/venv/bin/python tools/make_voice_refs.py [out_dir] [tts_dir]
Defaults: out_dir = ~/RoyVa/runtime/tts/refs, tts_dir = ~/RoyVa/runtime/tts (needs kokoro-v1.0.onnx and voices-v1.0.bin there)."""
import json
import sys
from pathlib import Path

import soundfile as sf
from kokoro_onnx import Kokoro

out = Path(sys.argv[1] if len(sys.argv) > 1 else "~/RoyVa/runtime/tts/refs").expanduser(); tts = Path(sys.argv[2] if len(sys.argv) > 2 else "~/RoyVa/runtime/tts").expanduser()
# About ten seconds of plain, natural, neutral speech: a reference works best when it is clean, steady and not emotional.
TEXT = ("Good evening, and welcome. Here is a quick look at what is happening around the world today. "
        "Some stories are serious, some are strange, and a few are simply hard to believe. Let us begin.")
VOICES = {"male": ("am_michael", "en-us"), "female": ("af_bella", "en-us")}
out.mkdir(parents=True, exist_ok=True); k = Kokoro(str(tts / "kokoro-v1.0.onnx"), str(tts / "voices-v1.0.bin")); man = {}
for gender, (voice, lang) in VOICES.items():
    s, sr = k.create(TEXT, voice=voice, speed=1.0, lang=lang); sf.write(str(out / f"{gender}.wav"), s, sr)
    man[gender] = {"file": f"{gender}.wav", "seconds": round(len(s) / sr, 1), "source": f"Kokoro preset voice {voice} (synthetic speech; Kokoro is Apache-2.0)", "gender": gender, "accent": lang}
    print(gender, voice, man[gender]["seconds"], "s", flush=True)
(out / "manifest.json").write_text(json.dumps(man, indent=1)); print("wrote", out / "manifest.json")
