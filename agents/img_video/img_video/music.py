"""The optional music of a video: a track picked by mood from a local library (12 instrumental tracks made once by ACE-Step; their prompts are in presets/songs/library_moods.json), mixed under the voices by video.mix_music.
Nothing here runs unless the request asks for music, and nothing needs the 3090 or the box at run time."""
import json
import os
from pathlib import Path

from . import compose, llm, songgen


def library_dir(cfg):
    d = (cfg.get("music") or {}).get("dir")
    return Path(os.path.expanduser(d)) if d else None


def load_library(cfg):
    """[{id, file, mood, path, ...}] for the manifest entries whose audio file exists; [] when there is no library, no manifest or a broken one."""
    root = library_dir(cfg)
    if not root or not (root / "manifest.json").is_file(): return []
    try: man = json.loads((root / "manifest.json").read_text())
    except (OSError, ValueError): return []
    return [dict(e, path=str(root / e["file"])) for e in (man if isinstance(man, list) else []) if isinstance(e, dict) and e.get("id") and e.get("file") and (root / str(e["file"])).is_file()]


def require(cfg):
    """Stops early, with the command to run, when music was asked for and there is no library."""
    lib = load_library(cfg)
    if not lib: raise RuntimeError(f"the music library is empty or missing in {library_dir(cfg) or '[music] dir (not set)'}: generate the 12 tracks from agents/img_video/presets/songs/library_moods.json with the local song service (scripts/local/acestep-rocm/acestep-local.sh) into that folder and add a manifest.json (library_moods.json)")
    return lib


def choose(cfg, want):
    """The library entry that fits `want` ({"mood": words}): the writer picks one id from the list; if it fails or names an id that is not there, the entry whose description shares the most words with the mood; None when nothing fits or no mood was given."""
    mood = " ".join(str((want or {}).get("mood") or "").split())
    lib = load_library(cfg)
    if not mood or not lib: return None
    ids = {e["id"]: e for e in lib}
    try:
        o = llm.ask_json(cfg["llm"], "You pick the background music of a video from a list of available tracks.",
                         f"Mood wanted: {mood}\nTracks:\n" + "\n".join(f"- {e['id']}: {e.get('mood', '')}" for e in lib) + "\nReturn JSON {\"id\": the id of the track that fits best}.", temperature=0.2, max_tokens=200)
        if isinstance(o, dict) and o.get("id") in ids: return ids[o["id"]]
    except llm.LLMError: pass
    w = compose.words(mood); score = {i: len(w & compose.words(e.get("mood", "") + " " + i.replace("_", " "))) for i, e in ids.items()}
    best = max(score, key=score.get) if score else None
    return ids[best] if best and score[best] > 0 else None


def make(cfg, mood, lyrics, seconds, d, log, fallback=None, bpm=None):
    """The track for a video: a song generated for it by the ACE-Step service (instrumental in the planner's mood, or sung when lyrics are given), else `fallback(mood)` (the local library) with the reason logged.
    None when no music is wanted. {"id", "path", "generated"}."""
    if not mood: return None
    m = cfg.get("music") or {}
    if m.get("generate", True):
        caption = mood.strip() + (", instrumental, no vocals" if not lyrics else ", with vocals")
        try:
            dst = songgen.generate(cfg, caption, lyrics or "", float(seconds) + 3, Path(d) / "song.wav", log=log, **({"bpm": bpm} if bpm else {})); log(f"  music: generated for this video ({caption[:60]}" + (f", {bpm} bpm" if bpm else "") + ")")
            return {"id": "generated", "path": str(dst), "generated": True}
        except songgen.SongError as e: log(f"  music: could not generate ({e}); using the library")
    return fallback(mood) if fallback else None
