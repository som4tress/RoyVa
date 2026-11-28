"""The picture approach measured over many runs on 2026-11-27, ported whole: a shot's picture is COMPOSED out of assets that were made once, instead of drawn from a long description of everything in it.
Videos only, switched by [director] assets; off (or no [edit] model configured) leaves the old long-per-shot-prompt path exactly as it was.

  ASSETS, made once before any shot is drawn:
    - a character the user attached a photo of is CROPPED out of that photo. NEVER redrawn: a redraw invented a different face, every time.
    - a character with no photo is DRAWN once by Qwen-Image 2.1, alone, full body, on a plain light grey background.
    - every place the shots use is DRAWN once, empty: "the plate".
    - a cropped asset then gets ONE edit by Qwen-Image-Edit: plain grey background, empty hands, plus anything the REQUEST adds to that person
      ("wearing black leather gloves"). That one edit is how an addition reaches every shot, because every shot is composed from this picture.
  KEYFRAMES: Qwen-Image-Edit 2511 composes each shot through TextEncodeQwenImageEditPlus, which labels the connected images "Picture 1/2/3".
    Picture 1 is the shot's plate, Pictures 2-3 the characters in the shot (at most two: three slots in all). The prompt NAMES each slot and never
    describes what it already shows - "Picture 1 is a race track" overrode the plate, "Picture 1 is the place" did not.
  CHECK: the shot's reference assets in a row ABOVE the candidate frame, stacked into ONE image (the vision model takes a single image), and one question:
    is each character the same creature as its reference, how many strangers appear, does the place match, is a head cut off. Up to [edit] candidates; the best is kept.

Batched on purpose: all the Qwen-Image work (characters, plates) runs first, then all the Qwen-Image-Edit work (the one edit per crop, then the keyframes),
because swapping the model on the 3090 costs about 40 s.
"""
import json
import re
import subprocess
import time

from . import comfy, llm, progress
from .guard import cut
from .jobs import fingerprint

FRAMINGS = ("wide", "medium", "close")
MAX_IN_SHOT = 2          # Picture 1 is the plate, so two characters fill the three slots the edit model is given
PROMPT_CEILING = 1800                                                            # the picture cap is 5000 and prompts of ~2000 ran clean on the box all day;
                                                                                 # 1000 was left over from the old box limit and squeezed out what a subject IS
PLATE_CHARS, ACTION_CHARS, LOOK_CHARS, APPEARANCE_CHARS, ADD_CHARS, NAME_CHARS = 500, 150, 70, 320, 160, 24
# Room for the plate's 40-70 words, a sentence of action, the style's look, a character's fixed appearance (director.CHAR_CAP_MAX), what the request adds to a photographed person, and a name.
# Sized together so the longest prompt built here - the compose prompt, which repeats every name twice - is exactly at the ceiling when every one of them is full. test_filmset checks that.


def on(cfg, req):
    """Whether this path draws the pictures: videos only, the switch on, an [edit] model named, and the 3090 drawing with Qwen-Image 2.1 (the assets and the plates are its text-to-image graph)."""
    e = cfg.get("edit") or {}
    if not (bool(req.get("video")) and bool((cfg.get("director") or {}).get("assets", False)) and e.get("unet") and e.get("clip") and e.get("vae")): return False
    return cfg["image"]["backend"] == "comfy" and comfy.backend(cfg["comfy"]) == "qwen-image-21"


# ---------------------------------------------------------------- what the director writes

PLACES_CLAUSE = (", \"places\" (every place these shots happen in, as few as the piece really needs: [{\"id\": a short lowercase handle, \"name\": the place in a few words, "
                 "\"plate\": the place with NOBODY in it, 40-70 words: ground, buildings or landscape, landmarks, what is near and far, the light and time of day}]; "
                 "each place is drawn once, empty, and every shot there is composed onto that one picture)")

SHOT_PLACE = ("Every shot_list entry also has \"place\" (one of the place ids) and \"framing\" (\"wide\", \"medium\" or \"close\"). Keep the SAME place for several shots in a row and change place only when the piece "
              "really moves on: the variety comes from the framing and from where the characters are in the place. Most shots are medium or close, because a face smaller than a thumbnail cannot be drawn well. ")

ACTION_RULE = ("The scene's subject is this moment's ACTION only: what the characters are doing, where they stand and which way they face. Never their clothes and never the place - the picture is composed from "
               "their own pictures and from a picture of the place, so describing either one again overrides it. ")


def _handle(v):
    return re.sub(r"[^a-z0-9_]+", "_", str(v or "").lower()).strip("_")


def norm_places(an, n):
    """The places and each shot's place and framing, whatever the model returned. A place without a plate is dropped, an unknown or missing shot place falls back to the shot before (else the first place),
    and the framing falls back to medium. Every shot is composed onto a plate, so a shot pointing at a place that was never described would have nothing to stand in."""
    places, seen = [], set()
    for p in (an.get("places") if isinstance(an.get("places"), list) else []):
        if not isinstance(p, dict): continue
        pid = _handle(p.get("id") or p.get("name"))
        if not pid or pid in seen or not str(p.get("plate") or "").strip(): continue
        seen.add(pid); places.append({"id": pid, "name": " ".join(str(p.get("name") or pid).split())[:60], "plate": cut(" ".join(str(p["plate"]).split()), PLATE_CHARS)})
    an["places"] = places
    prev = places[0]["id"] if places else ""
    for sh in (an.get("shot_list") or [])[:n]:
        pid = _handle(sh.get("place"))
        sh["place"] = pid if pid in seen else prev; prev = sh["place"] or prev
        sh["framing"] = sh["framing"] if sh.get("framing") in FRAMINGS else "medium"
    return an


def shot_spec(sh, ids, action):
    """What one shot needs from its assets: the place it is composed on, how much of that place the camera sees, who is in it (at most two) and what they are doing now."""
    return {"place": sh.get("place", ""), "framing": sh.get("framing", "medium") if sh.get("framing") in FRAMINGS else "medium",
            "who": list(ids)[:MAX_IN_SHOT], "action": cut(" ".join(str(action or "").split()), ACTION_CHARS)}


AT_ORDER = {"left": 0, "center": 1, "only": 1, "right": 2}


def _rank(subs, j):
    """Where subject j (1-based, as the photo descriptions list them) stands LEFT TO RIGHT among the people in that photo. The boxes the vision model returns are sorted by x, the description list is not:
    a photo whose people were listed right first would otherwise crop the wrong person onto the wrong character, which is the one failure this whole path exists to prevent."""
    if not 1 <= j <= len(subs): return 1
    order = sorted(range(len(subs)), key=lambda i: (AT_ORDER.get(subs[i].get("at"), 1), i))
    return order.index(j - 1) + 1


def assets(an, dec, look, subjects=()):
    """The assets to make once, before any shot: one picture per character and one per place used. A character the user photographed carries which photo they are in and where they stand in it
    left to right (`subjects` = what each photo shows, from director.describe_photos), so the crop takes the right one, and `add` is only what the REQUEST adds to them - their photo already shows the rest,
    and that addition is put on them by the one edit of the crop, which every shot then inherits. A character without a photo carries the look the director fixed for them."""
    stated = {c["id"]: (c.get("stated_look") or "").strip(" .") for c in (an.get("characters") or [])}
    inside = {c["id"]: (c.get("in") or []) for c in (an.get("characters") or [])}
    used = {sh.get("place") for sh in (an.get("shot_list") or [])}
    out = {"look": cut(" ".join(str(look or "").split()), LOOK_CHARS), "characters": [], "places": [p for p in (an.get("places") or []) if p["id"] in used]}
    for c in dec.get("cast") or []:
        a = {"id": c["id"], "name": cut(c["name"], NAME_CHARS)}
        if c.get("photo") and c.get("photos") and not c.get("portrait"):
            k = c["photos"][0]; j = min((int(x.split(".")[1]) for x in inside.get(c["id"], []) if x.startswith(f"{k}.") and x.split(".")[1].isdigit()), default=1)
            a["photo"] = k; a["person"] = _rank(subjects[k - 1] if 1 <= k <= len(subjects) else [], j); a["add"] = cut(stated.get(c["id"], ""), ADD_CHARS)
        a["look"] = cut(c.get("appearance") or "", APPEARANCE_CHARS)
        out["characters"].append(a)
    return out


# ---------------------------------------------------------------- the prompts (ported word for word: each one was measured against the alternatives)

CHAR_PROMPT = "{look}. A single {name}, alone, full body, standing, on a plain light grey background, nothing else in the picture. {style}"
PLATE_PROMPT = "{plate} Completely empty: no people and no animals anywhere. {style}"
CLEAN_PROMPT = ("Picture 1 shows one subject. Show that very same subject - whatever it is - alone and unchanged in every way, against a plain light grey background, evenly lit, "
                "nothing else in the picture and nothing held. Never replace it with a different kind of subject.")      # naming a kind here turned a photo of a dog into a woman
CLEAN_ADD = " The only change: {add}."

BOXES_ASK = ('Locate every subject in this picture - whatever it is. Return JSON {{"boxes": [{{"name": "...", "box": [x1,y1,x2,y2]}}]}} with one box around the WHOLE of each subject, '
             'coordinates 0 to 1000. Name them left to right using these names if they fit: {names}.')

FRAMING_WORDS = {"wide": "A wide shot: the characters are small in a broad view of the place.",
                 "medium": "A medium shot: the characters from about the knees up.",
                 "close": "A close shot: the characters from about the chest up, their faces clearly visible."}

PLATE_KEEP = {"wide": 1.0, "medium": 0.62, "close": 0.40}      # how much of the plate a framing sees: a close shot on the whole plate let the character crops swamp the place

CHECK_ASK = ('The top strip of this image shows {n} reference character picture(s), left to right: {names}. '
             'The picture BELOW the strip is one frame of a film that should show those same characters. '
             'Answer about the frame below only. Return JSON '
             '{{"same": {{{same}}}, "strangers": how many people, animals or characters appear in the frame that are NOT one of the references, '
             '"place_ok": true when the setting of the frame is {place} (false when it is somewhere else), '
             '"cut_off": true when a head is cut off by the top edge of the frame}}. '
             'A character "same" is true only when it is clearly the same creature as its reference - same kind of animal or person, same colours and markings. '
             'A rabbit drawn as a muscular human is NOT the same.')


def subject_label(name, look):
    """What a character's slot is called: their name and the few words that say what they ARE. The place is only
    named (describing it overrode its plate); a subject must be said, or the model keeps the colour and invents the rest."""
    look = " ".join(str(look or "").split())
    return f"{name}, {look.rstrip('. ')}" if look else name


def compose_prompt(labels, names, action, framing, look):
    """The prompt that composes one shot. `labels` are the slots in Picture order, starting with the place: ["the place", "Leo", ...].
    Every slot is NAMED and nothing in it is described: a slot described in words ("Picture 1 is a race track") overrode the picture connected to it, a slot merely named did not."""
    lines = " ".join(f"Picture {i} is {s}." for i, s in enumerate(labels, 1))
    if not names:                                                        # a shot of the place alone (scenery): nobody to put into it
        return f"{lines} Show this place exactly as it is - the same surroundings, the same time of day and the same light - with no people and no animals in it. {FRAMING_WORDS.get(framing, '')} {action} {look}".strip()
    who = " and ".join(names)
    return (f"{lines} Put {who} into the place of Picture 1 - exactly {len(names)} subject(s), nothing and nobody else. "
            f"Keep the place of Picture 1 exactly as it is - the same surroundings, the same time of day and the same light fill the whole frame. "
            f"Keep each subject exactly as it looks in its own picture - the same kind of creature or thing, the same shape, markings and every detail of it - "
            f"but relight it to match the light of Picture 1, and bring nothing from the background of its own picture. "
            f"Do not copy the pose of the subject pictures: pose each one as this shot says. "
            f"{FRAMING_WORDS.get(framing, '')} {action} Everyone's head is fully inside the frame. {look}")


def clean_prompt(add=""):
    """The ONE edit a cropped character gets: their photo's room off, their hands empty, and whatever the request adds to them put on - the only chance to add it, since every shot copies this picture."""
    return CLEAN_PROMPT + (CLEAN_ADD.format(add=add) if add else "")


# ---------------------------------------------------------------- pictures on disk (ffmpeg; no GPU)

def _sh(cmd): return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()


def size_of(p):
    w, h = _sh(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(p)]).split(",")[:2]
    return int(w), int(h)


def crop(src, dst, box, pad=0.06):
    """Cut one person out of the user's photo. `box` is [x1,y1,x2,y2] in 0-1000 as the vision model returns it, widened by `pad` so a tight box does not shave off hair or shoes."""
    pw, ph = size_of(src)
    x1, y1, x2, y2 = [v / 1000.0 for v in box]
    dx, dy = (x2 - x1) * pad, (y2 - y1) * pad
    x1, y1, x2, y2 = max(0.0, x1 - dx), max(0.0, y1 - dy), min(1.0, x2 + dx), min(1.0, y2 + dy)
    x, y = int(x1 * pw), int(y1 * ph)
    w, h = max(32, int((x2 - x1) * pw)), max(32, int((y2 - y1) * ph))
    _sh(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", f"crop={w}:{h}:{x}:{y}", str(dst)])
    return [w, h]


def plate_for(src, dst, framing):
    """Picture 1 of one shot: the plate, cropped to how much of the place this framing will show and scaled back up. A wide shot sees the whole plate, a close shot a small part of it enlarged,
    so the place stays a strong reference instead of being swamped by the character pictures next to it."""
    keep = PLATE_KEEP.get(framing, 0.62)
    pw, ph = size_of(src)
    w, h = max(32, int(pw * keep)), max(32, int(ph * keep))
    x, y = (pw - w) // 2, int((ph - h) * 0.35)                           # a touch above centre: eye level, not ground
    _sh(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", f"crop={w}:{h}:{x}:{y},scale={pw}:{ph}:flags=lanczos", str(dst)])
    return dst


def check_sheet(ref_paths, frame_png, dst):
    """One picture for the checker: the shot's reference characters in a row on top, the candidate frame below. The vision model takes a single image, so the comparison has to happen inside one frame."""
    tmp = dst.with_suffix(".refs.png"); fr = dst.with_suffix(".frame.png")
    fr.write_bytes(frame_png)
    n = len(ref_paths)
    if n:
        fil = ("".join(f"[{i}]scale=-2:360,pad=iw+6:360:0:0:black[r{i}];" for i in range(n))
               + "".join(f"[r{i}]" for i in range(n)) + (f"hstack=inputs={n}" if n > 1 else "null"))
        _sh(["ffmpeg", "-v", "error", "-y", *sum([["-i", str(p)] for p in ref_paths], []), "-filter_complex", fil, str(tmp)])
        w, _ = size_of(tmp)
        _sh(["ffmpeg", "-v", "error", "-y", "-i", str(tmp), "-i", str(fr), "-filter_complex", f"[1]scale={w}:-2[b];[0][b]vstack=inputs=2", str(dst)])
    else:
        _sh(["ffmpeg", "-v", "error", "-y", "-i", str(fr), "-c", "copy", str(dst)])
    for f in (tmp, fr):
        try: f.unlink()
        except OSError: pass
    return dst


def keyframe_size(cfg, caps, req):
    """The size a keyframe is drawn at: the job's aspect at the [edit] pixel count (1328x744 for 16:9, which is what was measured), rounded to multiples of 8. The clip stage downscales it;
    drawing at the clip size instead cost fine detail and nothing was saved (the edit model works at about 1 MP either way)."""
    e = cfg["edit"]; w, h = caps["aspect"][req["aspect"]]
    k = (int(e["width"]) * int(e["height"]) / float(w * h)) ** 0.5
    r8 = lambda x: max(256, int(round(x * k / 8)) * 8)
    return r8(w), r8(h)


# ---------------------------------------------------------------- the checker

def check_frame(cfg, refs, names, place, png, dst):
    """Is this candidate frame usable? Returns the problems found, [] when none. A check that cannot run (ffmpeg, the model, an unreadable answer) never fails a picture: it returns no problems,
    exactly as the measured implementation did - a broken checker must not throw away good frames."""
    ask = CHECK_ASK.format(n=len(refs), names=", ".join(names) or "none", place=place or "the place of the picture above it",
                           same=", ".join(f'"{n}": true or false' for n in names) or '"none": true')
    try:
        sheet = check_sheet(refs, png, dst)
        o = json.loads(llm.ask_about_image(cfg["llm"], sheet.read_bytes(), ask, max_tokens=200, json_mode=True))
    except Exception: return []                                          # noqa: BLE001
    if not isinstance(o, dict): return []
    bad = []
    if o.get("place_ok") is False: bad.append("the place does not match its plate")
    if o.get("cut_off") is True: bad.append("a head is cut off by the top edge")
    st = o.get("strangers")
    if isinstance(st, int) and not isinstance(st, bool) and st > 0: bad.append(f"{st} stranger(s) in the frame")
    same = o.get("same") if isinstance(o.get("same"), dict) else {}
    for nm in names:
        if same.get(nm) is False: bad.append(f"{nm} does not match their reference")
    return bad


# ---------------------------------------------------------------- the picture stage

def _seed(job, *parts): return int(fingerprint([job.id, *parts]), 16) % 2**31


def _boxes(cfg, photo, names, log):
    """Where each person is in the user's photo, left to right, as the local vision model sees them. [] when it cannot say: the character then keeps their whole photo as their asset (never a redraw)."""
    try:
        o = json.loads(llm.ask_about_image(cfg["llm"], photo.read_bytes(), BOXES_ASK.format(names=", ".join(names) or "the people in it"), max_tokens=300, json_mode=True))
        boxes = [b for b in (o.get("boxes") or []) if isinstance(b, dict) and isinstance(b.get("box"), list) and len(b["box"]) == 4 and all(isinstance(v, (int, float)) for v in b["box"])]
    except Exception as e:                                               # noqa: BLE001
        log(f"  could not find the people in photo {photo.name} ({str(e)[:80]}): the whole photo is used"); return []
    boxes.sort(key=lambda b: b["box"][0])
    return boxes


def _crops(job, cfg, spec, d):
    """Every photographed character cut out of their photo. No GPU and no drawing: a redraw of a photographed person invented a different face every time."""
    photos = job.reference_paths(); out = {}; byphoto = {}
    for a in spec["characters"]:
        k = a.get("photo")
        if not k or not 1 <= k <= len(photos): continue
        byphoto.setdefault(k, []).append(a)
    for k, who in byphoto.items():
        boxes = _boxes(cfg, photos[k - 1], [a["name"] for a in who], job.log)
        for a in who:
            p = d / f"char_{a['id']}.png"; i = int(a.get("person", 1)) - 1
            if 0 <= i < len(boxes):
                px = crop(photos[k - 1], p, boxes[i]["box"]); job.log(f"  asset {a['name']}: cropped out of photo {k} ({px[0]}x{px[1]} px), never redrawn")
            else:
                p = photos[k - 1]; job.log(f"  asset {a['name']}: photo {k} used whole (no box for person {i + 1} of it)")
            out[a["id"]] = p
    return out


def draw(job, cfg, caps, source, plate_size):
    """The asset path's whole picture stage: assets once, then one composed keyframe per shot, written to images/NN.png like any other picture so narration, clips and assembly see no difference.
    Returns the seconds the 3090 spent rendering. Called with the GPU lock already held."""
    base, c, e = cfg["comfy"]["url"], cfg["comfy"], cfg["edit"]
    comfy.edit_preflight(base, e)                                        # before a single asset is made: a missing edit model would otherwise surface only after all of them
    spec = source.assets; look = spec.get("look") or ""
    n = job.read("plan.json")["count"]; kw, kh = keyframe_size(cfg, caps, job.state["request"])
    d = job.dir / "assets"; d.mkdir(exist_ok=True); render = 0.0
    progress.update(pictures_done=0, pictures_total=n)                   # the assets take minutes before the first keyframe: the live status says 0/N instead of "waiting" all that time
    paths = _crops(job, cfg, spec, d)                                    # 1 the photographed characters: ffmpeg only

    drawn = {a["id"] for a in spec["characters"] if a["id"] not in paths}      # 2 all the Qwen-Image work in one block: the model is read from disk once (a swap costs about 40 s)
    for a in [x for x in spec["characters"] if x["id"] in drawn]:
        if a.get("photo"): job.log(f"  asset {a['name']}: photo {a['photo']} could not be read; drawn instead")      # should not happen: the photos are in the job folder
        pr = CHAR_PROMPT.format(look=(a.get("look") or a["name"]).strip(" ."), name=a["name"], style=look)
        png, s = comfy.generate_image(base, c, pr, int(e["asset_width"]), int(e["asset_height"]), _seed(job, "char", a["id"])); render += s
        p = d / f"char_{a['id']}.png"; p.write_bytes(png); paths[a["id"]] = p; job.log(f"  asset {a['name']}: drawn alone in {s:.1f}s")
    for pl in spec["places"]:
        pr = PLATE_PROMPT.format(plate=pl["plate"], style=look)
        png, s = comfy.generate_image(base, c, pr, *plate_size, _seed(job, "plate", pl["id"])); render += s
        p = d / f"plate_{pl['id']}.png"; p.write_bytes(png); paths[f"place:{pl['id']}"] = p; job.log(f"  plate {pl['name']}: drawn empty in {s:.1f}s")

    for a in spec["characters"]:                                         # 3 all the Qwen-Image-Edit work: the one edit of each crop, then the keyframes
        if a["id"] not in paths or a["id"] in drawn: continue
        add = (a.get("add") or "").strip(" .")
        try:
            png, s = comfy.edit_image(base, e, clean_prompt(add), [comfy.upload(base, paths[a["id"]].read_bytes(), f"{job.id[:24]}_raw_{a['id']}.png")], _seed(job, "clean", a["id"]), kw, kh, c["timeout"])      # at the keyframe size: this picture is what every shot copies, and a small one loses the face and the hands
            render += s; p = d / f"char_{a['id']}_clean.png"; p.write_bytes(png); paths[a["id"]] = p
            job.log(f"  asset {a['name']}: background cleaned in {s:.1f}s" + (f", plus what the request adds ({add})" if add else ""))
        except (comfy.ComfyError, OSError) as ex:
            job.log(f"  asset {a['name']}: the one edit failed ({str(ex)[:80]}); the plain crop is used")

    up = {k: comfy.upload(base, p.read_bytes(), f"{job.id[:24]}_{k}.png") for k, p in paths.items() if not k.startswith("place:")}      # the plates go up cropped to a framing, below; the job id keeps the shared box's input folder apart
    names = {a["id"]: a["name"] for a in spec["characters"]}; looks = {a["id"]: a.get("look") or "" for a in spec["characters"]}
    places = {p["id"]: p for p in spec["places"]}
    report = {}
    for i, x in source.items():
        f = x.get("film") or {}; pid = f.get("place") or (spec["places"][0]["id"] if spec["places"] else "")
        ids = [w for w in (f.get("who") or []) if w in paths][:MAX_IN_SHOT]; fr = f.get("framing", "medium")
        key = f"plate:{pid}:{fr}"
        if key not in up and f"place:{pid}" in paths:                    # one cropped plate per (place, framing), made and uploaded once
            pp = plate_for(paths[f"place:{pid}"], d / f"plate_{pid}_{fr}.png", fr)
            up[key] = comfy.upload(base, pp.read_bytes(), f"{job.id[:24]}_plate_{pid}_{fr}.png")
        slots = ([up[key]] if key in up else []) + [up[w] for w in ids]
        prompt = compose_prompt(["the place"] + [subject_label(names[w], looks.get(w)) for w in ids], [names[w] for w in ids], f.get("action", ""), fr, look)
        refs = [paths[w] for w in ids]; place_name = (places.get(pid) or {}).get("name", "")
        rows = []; best = None; t0 = time.time()
        for a_i in range(max(1, int(e.get("candidates", 5)))):
            try: png, s = comfy.edit_image(base, e, prompt, slots, _seed(job, "key", i, a_i), kw, kh, c["timeout"])
            except comfy.ComfyError as ex:
                rows.append({"attempt": a_i + 1, "ok": False, "problems": [str(ex)[:120]]}); job.log(f"  keyframe {i}: candidate {a_i + 1} failed ({str(ex)[:80]})"); continue
            render += s; t1 = time.time()
            bad = check_frame(cfg, refs, [names[w] for w in ids], place_name, png, d / f"check{i:02d}.png")
            rows.append({"attempt": a_i + 1, "ok": not bad, "problems": bad, "check_secs": round(time.time() - t1, 1)})
            if best is None or len(bad) < len(best[1]): best = (png, bad, a_i + 1)
            if not bad: break
        if best is None: raise comfy.ComfyError(f"no candidate of keyframe {i} could be composed")
        (job.dir / "images" / f"{i:02d}.png").write_bytes(best[0])
        if rows[-1]["attempt"] != best[2]: rows.append({"attempt": best[2], "ok": not best[1], "problems": best[1], "kept": True})      # result.json reads the last row: it must be the picture that was kept
        report[str(i)] = rows
        job.log(f"  keyframe {i}/{n} in {time.time() - t0:.1f}s from {len(rows)} candidate(s): " + ("clean" if not best[1] else "kept with " + "; ".join(best[1])[:150]))
        progress.update(pictures_done=i, pictures_total=n)
    job.write("verify.json", report)
    return render
