"""Write out the EXACT prompts a job's picture stage used: every asset, every plate, every keyframe.

The compose prompt is built at render time and handed to ComfyUI, so nothing on disk holds it. This rebuilds it
with the pipeline's own functions (filmset.compose_prompt, subject_label, with_policy) from direction.json,
items.json and the slot order the job log recorded - so it is the real text, not a paraphrase of it.

usage: dumpprompts.py <out.md> <job dir> [<job dir> ...]
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from img_video import config, filmset  # noqa: E402

cfg, _caps = config.load()
CLAUSE = (cfg.get("policy") or {}).get("image_text", "")
out = []


def dump(job):
    spec = json.loads((job / "items.json").read_text())["assets"]
    d = json.loads((job / "direction.json").read_text())
    log = (job / "log.txt").read_text() if (job / "log.txt").is_file() else ""
    look = spec.get("look") or ""
    names = {a["id"]: a["name"] for a in spec["characters"]}
    looks = {a["id"]: a.get("look") or "" for a in spec["characters"]}
    places = {p["id"]: p for p in spec["places"]}
    assets = job / "assets"
    byname = {v: k for k, v in names.items()}
    slot_of = {}                                        # shot -> the slot order the run really used
    for m in re.finditer(r"keyframe (\d+): subjects in slot order ([^(\n]+)", log):
        slot_of[int(m.group(1))] = [x.strip() for x in m.group(2).split(",")]

    out.append(f"\n\n## {job.name}\n")
    out.append(f"**Request** — {json.loads((job / 'state.json').read_text())['request'].get('query','')}\n")
    out.append(f"**Style line** — {look}\n")

    out.append("\n### Assets (each drawn once; every shot of that subject copies it)\n")
    for a in spec["characters"]:
        if (assets / f"char_{a['id']}_draw.png").is_file() or not (assets / f"char_{a['id']}.png").is_file():
            words = (a.get("look") or a["name"]).strip(" .")
            out.append(f"\n**{a['name']}** (drawn)\n```\n{filmset.with_policy(filmset.CHAR_PROMPT.format(look=words, name=a['name'], style=look), CLAUSE)}\n```\n")
        else:
            out.append(f"\n**{a['name']}** — cropped from a photo, never drawn: there is no prompt, the pixels are the subject.\n")

    out.append("\n### Plates (the place, drawn empty of every subject)\n")
    for p in spec["places"]:
        out.append(f"\n**{p['name']}**\n```\n{p.get('plate','')}\n```\n")

    out.append("\n### Keyframes (one per shot)\n")
    for k, s in enumerate(d["shots"], 1):
        f = s.get("film") or {}
        order = [byname[n] for n in slot_of.get(k, []) if n in byname] or [w for w in (f.get("who") or [])]
        pid, fr = f.get("place") or "", f.get("framing", "medium")
        has_plate = (assets / f"plate_{pid}_{fr}.png").is_file() or (assets / f"plate_{pid}.png").is_file()
        labels = (["the place"] if has_plate else []) + [filmset.subject_label(names[w], looks.get(w)) for w in order if w in names]
        pr = filmset.compose_prompt(labels, [names[w] for w in order if w in names], f.get("action", ""), fr,
                                    look, plate_words="" if has_plate else (places.get(pid) or {}).get("name", ""))
        out.append(f"\n**{k}. {s.get('topic','')}** — {fr} shot, slots: {', '.join(labels) or '(none)'}\n```\n{filmset.with_policy(pr, CLAUSE)}\n```\n")
        if s.get("motion"):
            out.append(f"*motion given to Wan:* `{s['motion']}`\n")


dest = Path(sys.argv[1])
out.append("# Picture-stage prompts\n")
out.append("Rebuilt with the pipeline's own functions. An asset cropped from a photo has no prompt by design: it is never redrawn.\n")
for a in sys.argv[2:]:
    j = Path(a)
    try:
        dump(j)
    except Exception as ex:
        out.append(f"\n\n## {j.name}\n\n(could not be dumped: {ex})\n")
dest.write_text("".join(out))
print(f"wrote {dest}  ({len(''.join(out))} characters)")
