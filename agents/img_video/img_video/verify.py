"""Picture check: does the rendered picture match what it was meant to show? Two steps, because asking "does it match?" directly makes the model agree too easily:
1. describe the picture factually without knowing the intent (objects, colors, positions, which way figures face); 2. compare that description with the intent, strictly.
On a mismatch the description is rewritten to state the failing details explicitly, and the picture is drawn again (see pipeline.images). Runs on the local model only."""
import json

from . import llm


def check(c, png, prompt, caption):
    """(ok, problems)."""
    desc = llm.ask_about_image(c, png, "Describe this picture factually and in detail without interpreting it: every object, its color, its position (left/right/center, foreground/background), "
                               "any text or lettering you can read (and whether it is garbled), and for every person or animal which way it faces (toward the viewer, away from the viewer, left, right) "
                               "and whether we see its face or its back. Plain text.", max_tokens=500)
    o = llm.ask_json(c, "You compare an intended picture with a factual description of the picture that was actually drawn.",
        f"The picture was supposed to show: {prompt}\nIt must illustrate this statement: {caption}\n\nFactual description of the actual picture:\n{desc}\n\n"
        "Compare point by point (objects, colors, directions, who faces what, positions, garbled or unwanted text). Be strict: a wrong direction, wrong color or missing object is a problem. "
        "Return JSON: {\"matches\": true or false, \"problems\": [short, specific mismatches; empty if none]}", temperature=0.1,
        check=lambda o: None if isinstance(o.get("matches"), bool) and isinstance(o.get("problems", []), list) else "need matches (boolean) and problems (list)")
    problems = [str(x)[:200] for x in o.get("problems", [])][:5]
    return (bool(o["matches"]) and not problems), problems


def fix_prompt(c, prompt, caption, problems):
    """The same picture idea, rewritten so the details that came out wrong are stated explicitly."""
    o = llm.ask_json(c, "You rewrite a picture description so an image model draws it correctly.",
        f"Picture description: {prompt}\nIt must illustrate: {caption}\nWhen it was drawn, these things were wrong: " + "; ".join(problems) + "\n\n"
        "Rewrite the description so that each wrong thing is stated explicitly and unambiguously (exact colors, positions, which way figures face, direction of lines), keeping the same idea; "
        "under 80 words, English. Return JSON: {\"image_prompt\": \"...\"}", temperature=0.4, check=lambda o: None if isinstance(o.get("image_prompt"), str) and len(o["image_prompt"]) > 20 else "need image_prompt")
    return o["image_prompt"].strip()


PICTURE_ASK = ('Look at this picture and answer about it only.\nExpected place: {place}.\n{subjects}'
               'Return JSON {{"place_ok": true or false (false when the background is a plain studio backdrop, a blank wall, or an interior that does not fit the expected place; true when it fits), {counts}}}.')


WEARS_ASK = (' Also add "wears_ok": true when every subject visibly wears every item listed for them (an item hidden by the framing counts as fine), false when a visible item is missing or different (bare hands where gloves are listed, a glove on one hand only, another colour; a pair such as gloves or boots must be on both sides), '
             'and "missing": the missing or different items, in a few words. Listed: {items}.')
EMPTY_ASK = (' Also add to the JSON "nobody": true when there are no people and no animals anywhere in the picture (false when there is any), '
             '"full_scene": true when the picture is a complete scene that fills the frame with ground and surroundings (false for a plain, white or blank background, or an object standing alone).')


SIZE_ASK = ('Locate {part} in this picture. Return JSON {{"boxes": [{{"name": str, "box": [x1, y1, x2, y2]}}]}} with one box per item, each around only that item, '
            'in coordinates from 0 to 1000 (left, top, right, bottom).')
SIZE_PARTS = {"person": "the FACE (forehead to chin) of every person", "animal": "the HEAD of every animal", "object": "the WHOLE of every {name}"}


def check_size(c, png, subjects, floors):
    """The subjects (reference-photo kinds) that are too small in the picture to keep their identity: [{"kind", "name", "pct", "floor"}], pct = the width of the identifying part as a percentage of the frame width.
    person: the largest face must reach the floor and the second at least 70% of it; animal: its head; object: the whole thing. One question per kind to the local vision model; an answer that cannot be read passes."""
    out, done = [], set()
    for sub in subjects or []:
        kind = sub.get("kind")
        if kind not in SIZE_PARTS or (kind != "object" and kind in done): continue
        done.add(kind) if kind != "object" else None
        part = SIZE_PARTS[kind].format(name=sub.get("name") or "object")
        try: o = json.loads(llm.ask_about_image(c, png, SIZE_ASK.format(part=part), max_tokens=250, json_mode=True))
        except Exception: continue                                                  # noqa: BLE001  (a check that cannot run never fails a picture)
        if not isinstance(o, dict) or not isinstance(o.get("boxes"), list): continue
        ws = sorted((((b["box"][2] - b["box"][0]) / 10.0) for b in o["boxes"] if isinstance(b, dict) and isinstance(b.get("box"), list) and len(b["box"]) == 4 and all(isinstance(v, (int, float)) for v in b["box"])), reverse=True)
        if not ws: continue
        floor = float(floors.get(kind, 0))
        small = ws[0] < floor or (kind == "person" and len(ws) > 1 and ws[1] < 0.7 * floor)
        if small: out.append({"kind": kind, "name": sub.get("name") or kind, "pct": ws[0], "floor": floor})
    return out


POSE_ASK = (' Also add to the JSON "pose_ok": true when every subject is in the pose and faces and moves the way this description gives, false when someone faces or moves the opposite way, sits, lies or stands still although the description has them moving.'
            ' Also add "size_ok": true when the subjects have plausible real-world sizes next to each other, false when one is clearly far too large or too small next to another (an animal far larger than a person).'
            ' Description: {desc}')


FACING_ASK = (' Also add "facing_ok": true when the camera sees {parts} (front or three-quarter view), false when any of them is seen from behind or is hidden.')


def check_picture(c, png, expect):
    """The narrow check of a picture that carries reference images: (ok, problems). One question to the local vision model: is the background the expected place, and does each expected subject appear exactly once?
    An answer that cannot be read passes the picture (this check never fails a job; the caller also accepts the picture when the call itself fails). expect = {"place": text, "subjects": [{"name", "look"}]}."""
    subs = [s for s in expect.get("subjects") or [] if s.get("name")]
    ask = PICTURE_ASK.format(place=expect["place"], subjects=("Expected subjects, each exactly once: " + "; ".join(f"{s['name']} ({s.get('look', '')})".replace(" ()", "") for s in subs) + ".\n") if subs else "",
                             counts=('"counts": {' + ", ".join(f'"{s["name"]}": how many times they appear' for s in subs) + "}") if subs else '"counts": {}')
    if expect.get("pose"): ask += POSE_ASK.format(desc=str(expect["pose"])[:400])
    if expect.get("empty"): ask += EMPTY_ASK
    wears = [x for x in subs if x.get("wears")]
    if wears: ask += WEARS_ASK.format(items="; ".join(f"{x['name']}: {x['wears']}" for x in wears))
    facing = [f for f in expect.get("facing") or [] if f.get("name")]                     # the first picture of a chained take: each photographed subject shows its identity
    if facing: ask += FACING_ASK.format(parts="; ".join(f"the {f.get('part', 'face')} of {f['name']}" for f in facing))
    try: o = json.loads(llm.ask_about_image(c, png, ask, max_tokens=200, json_mode=True))
    except ValueError: return True, []
    if not isinstance(o, dict): return True, []
    problems = []
    if wears and o.get("wears_ok") is False: problems.append("a subject's clothes or details do not match their description" + (f" ({str(o.get('missing'))[:80]})" if o.get("missing") else ""))
    if expect.get("empty") and o.get("nobody") is False: problems.append("people or animals are in a picture that must be empty")
    if expect.get("empty") and o.get("full_scene") is False: problems.append("not a complete scene (a plain or white background, or an object alone)")
    if o.get("place_ok") is False: problems.append(f"the background does not fit the place ({expect['place'][:80]})")
    if expect.get("pose") and o.get("size_ok") is False: problems.append("a subject has an implausible size next to another")
    if expect.get("pose") and o.get("pose_ok") is False: problems.append("a subject is not in the pose or direction of the description (facing or moving the wrong way, or still while it should move)")
    if facing and o.get("facing_ok") is False: problems.append("a photographed subject is seen from behind or hidden (" + ", ".join(f["name"] for f in facing) + "): the take needs their " + "/".join(dict.fromkeys(f.get("part", "face") for f in facing)))
    counts = o.get("counts") if isinstance(o.get("counts"), dict) else {}
    for s in subs:
        n = counts.get(s["name"])
        if isinstance(n, int) and not isinstance(n, bool) and n != 1: problems.append(f"{s['name']} appears {n} times, expected once")
    return not problems, problems
