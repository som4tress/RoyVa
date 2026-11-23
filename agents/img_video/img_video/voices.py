"""Several narrators for a narrated video (for example a male and a female anchor who trade lines). Pure helpers, no heavy imports: the voice worker (which runs in the Chatterbox venv) imports this file too.
Everything is optional: fewer than two narrators means the single-voice path that always existed."""
import json
import os
import re
from pathlib import Path

GENDERS = ("male", "female")
MAX_NARRATORS = 3


def norm_narrators(raw):
    """The director's `narrators` answer -> [{id, label, gender}] (one to three distinct narrators with a known gender), or [] when it names none (then nothing changes: the default voice)."""
    out, seen = [], set()
    for x in raw if isinstance(raw, list) else []:
        if not isinstance(x, dict) or str(x.get("gender") or "").strip().lower() not in GENDERS: continue
        label = " ".join(str(x.get("label") or x.get("id") or "").split())[:60]
        nid = re.sub(r"[^a-z0-9_]+", "_", str(x.get("id") or label).lower()).strip("_")
        if not nid or nid in seen: continue
        seen.add(nid); out.append({"id": nid, "label": label or nid, "gender": str(x["gender"]).strip().lower(), **({"character": x["character"].strip()} if isinstance(x.get("character"), str) and x["character"].strip() else {})})
    return out[:MAX_NARRATORS]


def emotion_params(emotions, name, exaggeration, cfg_weight):
    """(exaggeration, cfg_weight) of a named delivery from [emotions] in config.toml; an unknown or missing name keeps the default voice settings."""
    v = (emotions or {}).get(name) if isinstance(name, str) else None
    if isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(t, (int, float)) for t in v): return float(v[0]), float(v[1])
    return exaggeration, cfg_weight


def shot_args(shot, exaggeration, cfg_weight):
    """What the voice worker passes to the speech model for one shot: (exaggeration, cfg_weight, extra keyword arguments). A shot without its own voice gets the global settings and nothing else, as before."""
    kw = {"audio_prompt_path": shot["voice_ref"]} if shot.get("voice_ref") else {}
    return shot.get("exaggeration", exaggeration), shot.get("cfg_weight", cfg_weight), kw


def refs_dir(cfg):
    d = (cfg.get("voice") or {}).get("refs_dir")
    return Path(os.path.expanduser(d)) if d else None


def load_refs(cfg):
    """{gender: absolute path of a reference recording} for the files that exist in the voice pool (refs_dir/manifest.json, made by tools/make_voice_refs.py)."""
    d = refs_dir(cfg); out = {}
    if not d or not (d / "manifest.json").exists(): return out
    try: man = json.loads((d / "manifest.json").read_text())
    except (OSError, ValueError): return out
    for g, e in (man.items() if isinstance(man, dict) else []):
        f = d / str((e or {}).get("file") or "") if isinstance(e, dict) else None
        if g in GENDERS and f and f.is_file(): out[g] = str(f)
    return out


def require_refs(cfg, narrators):
    """Stops early, with a message that says what to do, when a narrator's gender has no reference recording."""
    refs = load_refs(cfg); miss = sorted({n["gender"] for n in narrators} - set(refs))
    if miss: raise RuntimeError(f"the voice pool has no {' / '.join(miss)} reference recording in {refs_dir(cfg) or '[voice] refs_dir (not set)'}: run tools/make_voice_refs.py first")
    return refs
