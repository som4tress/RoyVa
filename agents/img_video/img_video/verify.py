"""Picture check: one narrow question about a picture that carries reference images (the only ones where the reference's own background leaks or a subject is swapped for a second figure).
A picture that fails is drawn again with a new seed and the same words (see pipeline.images). Runs on the local vision model only."""
import json

from . import llm


PICTURE_ASK = ('Look at this picture and answer about it only.\nExpected place: {place}.\n{subjects}'
               'Return JSON {{"place_ok": true or false (false when the background is a plain studio backdrop, a blank wall, or an interior that does not fit the expected place; true when it fits), {counts}}}.')


POSE_ASK = (' Also add to the JSON "pose_ok": true when every subject is in the pose this description gives, false when someone sits, lies or stands still although the description has them moving.'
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
    facing = [f for f in expect.get("facing") or [] if f.get("name")]                     # the first picture of a chained take: each photographed subject shows its identity
    if facing: ask += FACING_ASK.format(parts="; ".join(f"the {f.get('part', 'face')} of {f['name']}" for f in facing))
    try: o = json.loads(llm.ask_about_image(c, png, ask, max_tokens=200, json_mode=True))
    except ValueError: return True, []
    if not isinstance(o, dict): return True, []
    problems = []
    if o.get("place_ok") is False: problems.append(f"the background does not fit the place ({expect['place'][:80]})")
    if expect.get("pose") and o.get("size_ok") is False: problems.append("a subject has an implausible size next to another")
    if expect.get("pose") and o.get("pose_ok") is False: problems.append("a subject is not in the pose of the description (sitting or standing still while it should move)")
    if facing and o.get("facing_ok") is False: problems.append("a photographed subject is seen from behind or hidden (" + ", ".join(f["name"] for f in facing) + "): the take needs their " + "/".join(dict.fromkeys(f.get("part", "face") for f in facing)))
    counts = o.get("counts") if isinstance(o.get("counts"), dict) else {}
    for s in subs:
        n = counts.get(s["name"])
        if isinstance(n, int) and not isinstance(n, bool) and n != 1: problems.append(f"{s['name']} appears {n} times, expected once")
    return not problems, problems
