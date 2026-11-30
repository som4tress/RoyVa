"""The picture approach measured over many runs on 2026-11-27, ported whole: a shot's picture is COMPOSED out of assets that were made once, instead of drawn from a long description of everything in it.
Videos only, switched by [director] assets; off (or no [edit] model configured) leaves the old long-per-shot-prompt path exactly as it was.

  ASSETS, made once before any shot is drawn:
    - a character the user attached a photo of is CROPPED out of that photo, one subject per crop box. NEVER redrawn: a redraw invented a different face, every time.
    - that crop is then MATTED (rembg, out of process, no GPU) and stood on a plain light grey canvas: its own pixels, untouched. The generative "clean" edit this replaced redrew the
      subject - on a small dark night photo a photographed woman came back as a visibly different one (measured 2026-11-28).
    - a character with no photo is DRAWN once by Qwen-Image 2.1, alone and whole, on a plain light grey background.
    - every place the FIRST n shots use is DRAWN once, empty of every subject: "the plate".
    - ONE edit by Qwen-Image-Edit, at the picture's own aspect, is kept for the case where the REQUEST adds something to a photographed subject ("wearing black leather gloves"): it is done on the
      MATTED picture, and it is how an addition reaches every shot, because every shot is composed from this picture. A matte that fails falls back to that same edit cleaning the raw crop.
  EVERYTHING HERE IS A SUBJECT - a person, a dog, a car, a product - so no prompt below may describe one as a body: "from the chest up" and "everyone's head in frame" ask a dog or a car for
  anatomy it has not got (the measured failure of the same shape: a dog once described as a person). A render that fails (an asset, a plate) is never fatal: its shots are composed without it, the place in words instead of a plate.
  KEYFRAMES: Qwen-Image-Edit 2511 composes each shot through TextEncodeQwenImageEditPlus, which labels the connected images "Picture 1/2/3".
    Picture 1 is the shot's plate, Pictures 2-3 the characters in the shot (at most two: three slots in all). The prompt NAMES each slot and never
    describes what it already shows - "Picture 1 is a race track" overrode the plate, "Picture 1 is the place" did not.
  CHECK: the shot's reference assets in a row ABOVE the candidate frame, stacked into ONE image (the vision model takes a single image), and one question:
    is each subject the same thing as its reference, how many strangers appear, does the place match, is a subject cut off. Up to [edit] candidates; the best is kept,
    and "best" weighs a subject that is not its reference, or a stranger, above any framing nit (the count alone ranked them level).
    When EVERY candidate has an identity problem the shot gets one last attempt SIMPLIFIED - its single most important subject and a plain action - because most of those failures are
    several subjects confused with each other; if that is not clean either, the best candidate is published and SAID to be published with problems, in the log and in verify.json.
  A DRAWN asset is checked the same way before anything is built on it (measured 2026-11-28: a weak drawn character - no robes, no glasses - was the reference for all seven shots of a run)
    and redrawn up to [edit] asset_candidates times. A PHOTOGRAPHED asset is never redrawn: its matte is checked for "one subject, plain background" and kept whatever the answer (rembg is
    deterministic, and the only other way to make it is the redraw this replaced); when an addition is edited onto it, that edit is checked the same way and re-done up to the same number of times.

Batched on purpose: all the Qwen-Image work (characters, plates) runs first, then all the Qwen-Image-Edit work (the one edit per crop, then the keyframes),
because swapping the model on the 3090 costs about 40 s.
"""
import collections
import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import comfy, compose, llm, progress
from .guard import cut
from .jobs import fingerprint

FRAMINGS = ("wide", "medium", "close")
MAX_IN_SHOT = 2          # Picture 1 is the plate, so two characters fill the three slots of the stock edit node: a fixed limit, not a setting
PROMPT_CEILING = 2500                                                            # the picture cap is 5000 and prompts of ~2000 ran clean on the box all day;
                                                                                 # 1000 was left over from the old box limit and squeezed out what a subject IS; the action limit went 150 -> 500 on 2026-11-29 (a cut mid-sentence), so the ceiling the test checks went 1800 -> 2500
PLATE_CHARS, ACTION_CHARS, LOOK_CHARS, APPEARANCE_CHARS, ADD_CHARS, NAME_CHARS = 900, 500, 200, 480, 160, 24      # 2026-11-29: plate 500 -> 900, action 150 -> 500 (800 would take a typical character share of the prompt from 21% to 17%; the owner saw the pose break at 7%), look 70 -> 200, appearance 320 -> 480 (all sized when the prompt cap was 500; it is 5000)
# Room for the plate's 40-70 words, a sentence of action, the style's look, a character's fixed appearance (director.CHAR_CAP_MAX), what the request adds to a photographed person, and a name.
# Sized together so the longest prompt built here - the compose prompt, which repeats every name twice - is exactly at the ceiling when every one of them is full. test_filmset checks that.




def max_in_shot(cfg):
    """Subjects one keyframe may hold: MAX_IN_SHOT. Kept as a function so the director and the keyframe loop ask one place; `[edit] max_in_shot` is NOT read any more (a value above 2 would need a node with more than three picture slots, which this box does not have)."""
    return MAX_IN_SHOT


def on(cfg, req):
    """Whether this path draws the pictures: videos only, the switch on, an [edit] model named, and the 3090 drawing with Qwen-Image 2.1 (the assets and the plates are its text-to-image graph)."""
    e = cfg.get("edit") or {}
    if not (bool(req.get("video")) and bool((cfg.get("director") or {}).get("assets", False)) and e.get("unet") and e.get("clip") and e.get("vae")): return False
    return cfg["image"]["backend"] == "comfy" and comfy.backend(cfg["comfy"]) == "qwen-image-21"


# ---------------------------------------------------------------- what the director writes

PLACES_CLAUSE = (", \"places\" (every place these shots happen in, as few as the piece really needs: [{\"id\": a short lowercase handle, \"name\": the place in a few words, "
                 "\"plate\": the place with NONE of the characters in it, whatever they are - no person, no animal, no vehicle, no object the piece is about - 40-70 words: ground, buildings or landscape, landmarks, what is near and far, the light and time of day}]; "
                 "each place is drawn once, empty, and every shot there is composed onto that one picture)")

SHOT_PLACE = ("Every shot_list entry also has \"place\" (one of the place ids) and \"framing\" (\"wide\", \"medium\" or \"close\"). Keep the SAME place for several shots in a row and change place only when the piece "
              "really moves on: the variety comes from the framing and from where the characters are in the place. Most shots are medium or close, because a subject smaller than a thumbnail cannot be drawn well. "
              "EXCEPT when the whole piece takes place in one fixed place seen from a camera that does not travel (a studio, a desk, a room): then EVERY shot has the SAME framing, because a camera that does not move does not change its distance between shots. ")

SHOT_LIMIT = ("A shot holds at most {n} characters in all: list no more than {n} in \"characters\", and when the story has more characters give each shot to the ones it is about and keep the others out of it. ")
SCENE_LIMIT = ("This shot holds at most {n} characters, so the scene shows only the characters listed here and never names, mentions or hints at any other character. ")
SCENE_PLACE = ("This shot happens in {place}, which looks like this: {plate} The picture of that place is supplied: the scene says only what the characters do there. "
               "It never names, describes or moves them to any other place (no bridge, hall, room, tower or landscape of your own). ")
PLACE_NOTE = "This shot happens in {place}, but your scene names {other}: write it again so that the characters only do something in {place}, without naming {other}. "
# Measured 2026-11-29 on job 20261129-153853 (Leo and Harry at Hogwarts): all 7 actions said "the stone viaduct bridge" because the research text named it, while the planner had put the shots at the entrance hall,
# the great hall exterior, the greenhouse and the astronomy tower. The writer was never told the shot's place. The prompt then said "keep the place of Picture 1 exactly as it is" AND "Leo trots on the stone viaduct
# bridge"; the model took the words and drew a wooden bridge over a lake: 4 of 7 keyframes shipped "the place does not match its plate", 485 of 602 s of keyframe render time went on candidates that could not pass.
OMIT_NOTE = "Your last answer named {names}, who are NOT in this shot (a shot holds at most {n} characters): write it again without them. "


ACTION_RULE = ("The scene's subject is this moment's ACTION only: what the characters are doing, where they stand and which way they face. Never how they look (clothes, coat, paint, markings) and never the place - the picture is composed from "
               "their own pictures and from a picture of the place, so describing either one again overrides it. "
               "Every shot must SHOW each character it names well enough to recognise them: the part of them that tells you which one they are must be in the frame. "
               "Never write a shot of only a detail of them - their hands, their feet, a thing they hold, their back. A shot that hides them is animated into somebody else. ")
# That last rule is not style: measured 2026-11-28 (job 20261128-181602 clip 6). The writer asked for "a close-up shot focusing on the intertwined hands", the keyframe faithfully showed hands
# and waists with both heads out of frame, and Wan - having no face to hold on to - ended the clip on two completely different people. The cure has to start here, because once the shot is
# written that way the picture is correct and every check downstream is arguing with the script.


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


def place_clash(places, place_id, text):
    """The names of OTHER places the text refers to: a place is referred to by the words that tell it from this shot's own place ("great" and "exterior" for "Great Hall Exterior" in a shot at "Hogwarts Entrance Hall";
    "hall" is shared, so it proves nothing). `places` are the normalised plan places [{id, name, plate}]. Empty when the shot's place is unknown or nothing else is named."""
    here = next((p for p in places if p["id"] == place_id), None)
    if not here: return []
    mine = compose.words(here["name"]) | compose.words(str(here["id"]).replace("_", " ")) | compose.words(here.get("plate") or "")      # what the shot's OWN place is called or described is never a clash ("steps into the hall" at "Moving Staircases", whose plate is a hallway: job 20261129-160618, shot 3)
    tw = compose.words(text); out = []
    for p in places:
        if p["id"] == place_id: continue
        own = compose.words(p["name"]) - mine
        if own and own & tw: out.append(p["name"])
    return out


def cut_sentence(text, n):
    """`text` cut to at most `n` characters at the END OF A SENTENCE, never in the middle of one. The limit used to be 150 characters cut at a word: the action of keyframe 1 of job 20261129-153853 (380 characters)
    reached the picture model as "...facing slightly toward the camera to" with the next sentence of the prompt glued on, and everything Harry does was gone. 150 dated from the 500-character prompt cap; the cap is 5000.
    When the first sentence alone is longer than `n` it is cut at a clause or a word and closed with a full stop, so what follows in the prompt never runs on from it."""
    t = " ".join(str(text or "").split())
    if len(t) <= n: return t if not t or t[-1] in ".!?" else t + "."
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", t[:n + 1])]
    if ends and ends[-1] >= n // 3: return t[:ends[-1]].strip()
    commas = [m.start() for m in re.finditer(r"[,;](?=\s)", t[:n])]
    c = t[:commas[-1]] if commas and commas[-1] >= n // 2 else cut(t, n)
    return c.rstrip(" ,;:-") + "."


def lock_framing(an, n, log=None):
    """A fixed set keeps ONE framing. The planner's own `set` field says the piece happens in one unchanging place seen from a camera that does not travel; the planner nevertheless varied the framing
    (wide, medium, close...), and every shot is composed on its own, so at each of the dissolves between shots the anchor jumped in size and position and the desk changed shape (job 20261129-171355: SSIM
    0.21-0.51 between the last frame of one clip and the first of the next, the owner: "camera movement looked like a sudden jerk"). When `set` is non-empty AND every one of the first `n` shots is in one place,
    all of them take the framing most of them already had (the first one seen on a tie). A piece that moves between places, or has no `set`, is left alone. Returns the framing it locked, or None."""
    if not str(an.get("set") or "").strip(): return None
    shots = (an.get("shot_list") or [])[:n]
    if len({sh.get("place") for sh in shots}) != 1: return None
    frs = [sh.get("framing") for sh in shots if sh.get("framing") in FRAMINGS]
    if len(set(frs)) < 2: return None
    one = collections.Counter(frs).most_common(1)[0][0]
    for sh in shots: sh["framing"] = one
    if log: log(f"  fixed set: every shot uses one framing ({one}), the camera does not travel")
    return one


def shot_spec(sh, ids, action, limit=MAX_IN_SHOT):
    """What one shot needs from its assets: the place it is composed on, how much of that place the camera sees, who is in it (at most two) and what they are doing now."""
    return {"place": sh.get("place", ""), "framing": sh.get("framing", "medium") if sh.get("framing") in FRAMINGS else "medium",
            "who": list(ids)[:limit], "action": cut_sentence(action, ACTION_CHARS)}


AT_ORDER = {"left": 0, "center": 1, "only": 1, "right": 2}


def _rank(subs, j):
    """Where subject j (1-based, as the photo descriptions list them) stands LEFT TO RIGHT among the people in that photo. The boxes the vision model returns are sorted by x, the description list is not:
    a photo whose people were listed right first would otherwise crop the wrong person onto the wrong character, which is the one failure this whole path exists to prevent."""
    if not 1 <= j <= len(subs): return 1
    order = sorted(range(len(subs)), key=lambda i: (AT_ORDER.get(subs[i].get("at"), 1), i))
    return order.index(j - 1) + 1


FILLER = {"a", "an", "the", "of", "in", "with", "and", "is", "are", "his", "her", "its", "their", "wearing", "worn"}


def said_by_user(stated, query):
    """Only the parts of a subject's stated look that the user actually wrote. The writer fills `stated_look` with its own
    description of the subject, and passing that to the one edit told the model to CHANGE the subject into its own description."""
    q = set(re.findall(r"[a-z]+", (query or "").lower()))
    keep = [it for it in re.split(r"[,;]", stated or "") if (w := set(re.findall(r"[a-z]+", it.lower())) - FILLER) and w <= q]
    return ", ".join(x.strip(" .") for x in keep if x.strip(" ."))


def assets(an, dec, look, subjects=(), n=None, query=""):
    """The assets to make once, before any shot: one picture per character and one per place used. A character the user photographed carries which photo they are in and where they stand in it
    left to right (`subjects` = what each photo shows, from director.describe_photos), so the crop takes the right one, and `add` is only what the REQUEST adds to them - their photo already shows the rest,
    and that addition is put on them by the one edit of the crop, which every shot then inherits. A character without a photo carries the look the director fixed for them.
    `n` is how many shots are really made: only the places those shots use get a plate."""
    stated = {c["id"]: (c.get("stated_look") or "").strip(" .") for c in (an.get("characters") or [])}
    inside = {c["id"]: (c.get("in") or []) for c in (an.get("characters") or [])}
    used = {sh.get("place") for sh in (an.get("shot_list") or [])[:n]}   # the FIRST n shots are the ones that get made: a place only a dropped shot used cost a whole plate render for nothing
    out = {"look": cut(" ".join(str(look or "").split()), LOOK_CHARS), "characters": [], "places": [p for p in (an.get("places") or []) if p["id"] in used]}
    for c in dec.get("cast") or []:
        a = {"id": c["id"], "name": cut(c["name"], NAME_CHARS)}
        if c.get("photo") and c.get("photos") and not c.get("portrait"):
            k = c["photos"][0]; j = min((int(x.split(".")[1]) for x in inside.get(c["id"], []) if x.startswith(f"{k}.") and x.split(".")[1].isdigit()), default=1)
            a["photo"] = k; a["person"] = _rank(subjects[k - 1] if 1 <= k <= len(subjects) else [], j); a["add"] = cut(said_by_user(stated.get(c["id"], ""), query), ADD_CHARS)
        a["look"] = cut(c.get("appearance") or "", APPEARANCE_CHARS)
        out["characters"].append(a)
    return out


# ---------------------------------------------------------------- the prompts (ported word for word: each one was measured against the alternatives)

CHAR_PROMPT = ("{look}. A single {name}, alone, the whole of it in view and nothing cut off, on a plain light grey background, nothing else in the picture. "      # not "full body, standing": a car has no body and a dog does not stand like a person
               "The ENTIRE subject is inside the picture from its topmost point to its lowest point, seen from far enough away that empty background is clearly visible above it "
               "and below it. Nothing of it touches any edge of the picture. {style}")
# The second sentence and the taller canvas ([edit] asset_height) are BOTH needed, measured on the box 2026-11-28: "the whole of it in view and nothing cut off" alone gave a portrait
# cropped at the thigh in 3 of 3 draws (bottom edge 85-100%); the taller canvas alone gave 0 of 2; the two together gave 7 of 7 whole, across a person, a car and a dog.
PLATE_PROMPT = "{plate} Completely empty of every subject: no people, no animals, no vehicles, nothing that a shot could be about. {style}"      # "no people and no animals" leaves a car or a product free to be drawn into its own plate
CLEAN_PROMPT = ("Picture 1 shows one subject. Show that very same subject - whatever it is - alone and unchanged in every way, against a plain light grey background, evenly lit, "
                "nothing else in the picture and nothing held. Never replace it with a different kind of subject.")      # naming a kind here turned a photo of a dog into a woman
CLEAN_ADD = " The only change: {add}."

BOXES_ASK = ('Locate every subject in this picture - whatever it is. Return JSON {{"boxes": [{{"name": "...", "box": [x1,y1,x2,y2]}}]}} with EXACTLY ONE box per subject, around the WHOLE of '
             'that one subject and nothing else, coordinates 0 to 1000. Keep every box tight: it must not contain any part of a neighbouring subject, however close they stand. '
             'Name them left to right using these names if they fit: {names}.')
# One box = one subject, tight: everything inside the crop is foreground to the matting model, so a box holding two subjects mattes both of them (the one thing the real matte got wrong on 2026-11-28).

FRAMING_WORDS = {"wide": "A wide shot: the subjects are small in a broad view of the place.",      # kind-neutral on purpose: knees and chests belong to people, and the subject here may be a dog, a car or a product
                 "medium": "A medium shot: the upper two thirds of each subject.",
                 "close": "A close shot: the upper third of each subject fills the frame, its details clearly visible."}

PLATE_KEEP = {"wide": 1.0, "medium": 0.62, "close": 0.40}      # how much of the plate a framing sees: a close shot on the whole plate let the character crops swamp the place

SIMPLE_ACTION = "The subject is simply in the place, calm and plainly visible, doing nothing else."      # the last attempt of a shot nothing clean came out of: kind-neutral, because the subject may be a dog, a car or a product

CHECK_ASK = ('The top strip of this image shows {n} reference subject picture(s), left to right: {names}. '
             'The picture BELOW the strip is one frame of a film that should show those same subjects. '
             'Answer about the frame below only. Return JSON '
             '{{"same": {{{same}}}, "strangers": how many subjects appear in the frame that are NOT one of the references - people, animals, or anything of the same kind as a reference; '
             'what belongs to the place itself (its buildings, furniture and plants) does not count, '
             '"place_ok": true when the setting of the frame is {place} (false when it is somewhere else), '
             '"cut_off": true when the top of a subject is cut off by the top edge of the frame, '
             '"identified": {{{ident}}} - for each one, true when the frame shows enough of that subject to tell it apart from another of its own kind, '
             'false when the frame shows only a small part of it, or only its far side, or otherwise hides what makes it itself, '
             '"figures": how many separate subjects are in the frame, of whatever kind - people, animals, vehicles, objects, '
             '"twinned": true when the same subject appears MORE THAN ONCE in the frame, false otherwise}}. '
             'A subject "same" is true only when it is clearly the same thing as its reference - the same kind of creature or object, same colours and markings. '
             'A rabbit drawn as a muscular human is NOT the same.')
# "twinned" exists because "strangers" cannot see a DUPLICATE: a second Harry Potter beside the first IS one of the references, so "subjects that are NOT a reference" is honestly zero, and a
# frame with two of him shipped as clean (job 20261128-144809, shot 1). Measured 2026-11-28 over 160 keyframes already on disk: 8 of them (5%) hold a duplicate, and NONE was ever reported.
# The wording was chosen by measurement, not by reasoning: asking per name ("how many times does Harry Potter appear", which is what the old verify.check_picture asks) answered 1 on that very
# frame, and per-name attribution was wrong again on a clean one. Counting figures first and then asking whether one is repeated was right on all four frames it was tried on, and it names no
# kind of thing, so it holds for a person, a car, a dog or a soap bottle alike.
# The strangers question must mean any subject that is not a reference (a car or a product is a subject too), but NOT the place's own contents: counting the plate's benches and trees
# would risk failing every candidate of every shot and burning five renders apiece on the shared box. A second car in a car video is still a stranger - it is the same kind as the reference.


def subject_label(name, look):
    """What a character's slot is called: their name and the few words that say what they ARE. The place is only
    named (describing it overrode its plate); a subject must be said, or the model keeps the colour and invents the rest."""
    look = " ".join(str(look or "").split())
    return f"{name}, {look.rstrip('. ')}" if look else name


def compose_prompt(labels, names, action, framing, look, plate_words=""):
    """The prompt that composes one shot. `labels` are the slots in Picture order, starting with the place: ["the place", "Leo", ...].
    Every slot is NAMED and nothing in it is described: a slot described in words ("Picture 1 is a race track") overrode the picture connected to it, a slot merely named did not.
    `plate_words` is the place in WORDS and is set only when its plate could not be drawn: then there is no Picture 1 to point at, and no picture left for the words to override."""
    lines = " ".join(f"Picture {i} is {s}." for i, s in enumerate(labels, 1))
    where = plate_words or "the place of Picture 1"
    if not names:                                                        # a shot of the place alone (scenery): no subject to put into it
        return f"{lines} Show {where} exactly as it is - the same surroundings, the same time of day and the same light - with no subject of any kind in it: no people, no animals, no vehicles. {FRAMING_WORDS.get(framing, '')} {action} {look}".strip()
    who = " and ".join(names)
    keep = (f"The place is {plate_words}: the same surroundings, the same time of day and the same light fill the whole frame. " if plate_words else
            "Keep the place of Picture 1 exactly as it is - the same surroundings, the same time of day and the same light fill the whole frame. ")
    return (f"{lines} Put {who} into {where} - exactly {len(names)} subject(s), nothing and nobody else. ".lstrip() + keep +
            f"Keep each subject exactly as it looks in its own picture - the same kind of creature or thing, the same shape, markings and every detail of it - "
            f"but relight it to match the light of {'Picture 1' if not plate_words else 'the place'}, and bring nothing from the background of its own picture. "
            f"Do not copy the pose of the subject pictures: pose each one as this shot says. "
            f"{FRAMING_WORDS.get(framing, '')} {action} The top of every subject is fully inside the frame. {look}")      # never "everyone's head": the subject may be a car


def clean_prompt(add=""):
    """The ONE edit a cropped character gets: their photo's room off, their hands empty, and whatever the request adds to them put on - the only chance to add it, since every shot copies this picture."""
    return CLEAN_PROMPT + (CLEAN_ADD.format(add=add) if add else "")


def with_policy(prompt, clause):
    """The no-text clause ([policy] image_text) appended exactly as the old path appends it to every picture prompt (pipeline.py), down to the trailing "., " it strips first: measured 2026-11-16,
    without it Qwen-Image writes garbled or Chinese labels onto diagram-like pictures. Every prompt this path posts goes through here; an empty clause changes nothing."""
    return ", ".join(p for p in (str(prompt).strip().rstrip(". ,"), str(clause or "").strip()) if p)


# ---------------------------------------------------------------- pictures on disk (ffmpeg; no GPU)

def _sh(cmd): return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()


def size_of(p):
    w, h = _sh(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(p)]).split(",")[:2]
    return int(w), int(h)


MIN_BOX_AREA = 0.004      # 0.4% of the photo: smaller than that is not a subject but a model that answered in 0..1 (a silent 32x32 asset) or a stray box


def _ordered(box):
    """One box as [x1, y1, x2, y2] in 0..1000, corners in order and clamped, or None when it is not a box at all. The model has swapped the corners and it has run past 1000
    (an ffmpeg error nothing catches in _crops, which kills the job)."""
    try: v = [float(x) for x in box]
    except (TypeError, ValueError): return None
    if len(v) != 4 or any(x != x for x in v): return None                # noqa: PLR0124  NaN compares false against itself
    x1, x2 = sorted((v[0], v[2])); y1, y2 = sorted((v[1], v[3]))         # reversed corners: ordered, never dropped (dropping one shifts every later subject onto their neighbour's box)
    return [min(1000.0, max(0.0, c)) for c in (x1, y1, x2, y2)]


def box_01(box):
    """One box the vision model returned, as (x1, y1, x2, y2) in 0..1 of the photo, or None when it is unusable. The model is asked for 0..1000 and mostly obeys, but it has answered
    0..1, which crops a 32x32 sliver in silence. Order and clamp, then judge the area."""
    v = _ordered(box)
    if v is None: return None
    x1, y1, x2, y2 = [c / 1000.0 for c in v]
    return None if (x2 - x1) * (y2 - y1) < MIN_BOX_AREA else (x1, y1, x2, y2)


INSIDE = 0.8      # a box covering this much of another ON THE SPLIT AXIS has swallowed it rather than merely touched it: splitting that pair at the middle would cut the smaller subject in half
SIDE = 0.1        # how far past the swallowed box the wide one must reach for that side to count as a real overhang (of the swallowed box's own width)
MAX_CUT = 0.35    # a one-sided cut taking more than this share of the wide box is an AMPUTATION, not a separation, and is refused (measured 2026-11-28: two people leaning together, the
                  # wide box cut back to its neighbour's edge lost 45% of its width - and the owner's head with it, because he was leaning toward her. Every shot then invented his face.
                  # A pair that cannot be parted by a rectangle is cropped WHOLE, as one asset both characters share: measured good on job 20261128-121307, both faces intact.


def separate(boxes, log=lambda m: None):
    """The same boxes, shrunk until no two of them overlap. ONE box must hold ONE subject, because everything inside the crop is foreground to the matting model: a box with the neighbour's
    shoulder in it mattes two subjects, which is the one thing the real matte got wrong. A pair is split along the axis they overlap LEAST - the gap two subjects standing side by side are
    really apart on - at the midpoint between their centres held inside the overlap: that is the middle of the overlap when the pair is even, and leaves the larger share to the box the
    overlap lies nearer to when it is not. Nothing is dropped or reordered: a box's place in this list is the subject it belongs to (see _rank)."""
    out = [_ordered(b) for b in boxes]
    for i, a in enumerate(out):
        for b in out[i + 1:]:
            if a is None or b is None: continue
            ov = [min(a[k + 2], b[k + 2]) - max(a[k], b[k]) for k in (0, 1)]
            if min(ov) <= 0: continue                                    # they do not overlap at all: nothing to split
            k = 0 if ov[0] <= ov[1] else 1
            if ov[k] >= INSIDE * min(a[k + 2] - a[k], b[k + 2] - b[k]):      # one box has swallowed the other: the middle of that overlap runs through the smaller subject, so it is not where they part
                nar, wid = (a, b) if a[k + 2] - a[k] <= b[k + 2] - b[k] else (b, a)
                slack = SIDE * (nar[k + 2] - nar[k]); over = (nar[k] - wid[k] > slack, wid[k + 2] - nar[k + 2] > slack)
                if over[0] == over[1]:                                   # it reaches past on both sides (one subject standing in front of another) or on neither (two boxes of the same subject): nothing can be cut without cutting a subject
                    log(f"  boxes {[round(c) for c in a]} and {[round(c) for c in b]} sit inside one another: left as they are, splitting them would cut a subject in half"); continue
                span, edge = wid[k + 2] - wid[k], (nar[k] if over[0] else nar[k + 2])
                lost = (wid[k + 2] - edge) if over[0] else (edge - wid[k])
                if span > 0 and lost > MAX_CUT * span:                    # the cut would take most of the wide subject with it: it is leaning over its neighbour, not merely standing beside them
                    log(f"  boxes {[round(c) for c in a]} and {[round(c) for c in b]} cannot be parted by a rectangle (the cut would take {lost / span * 100:.0f}% of the wider one): left whole, they are cropped together as ONE asset"); continue
                if over[0]: wid[k + 2] = nar[k]                           # it reaches past on ONE side only: it is the wide box that took the neighbour in, so it is cut back to that neighbour's edge and the smaller subject stays whole
                else: wid[k] = nar[k + 2]
                continue
            ca, cb = (a[k] + a[k + 2]) / 2, (b[k] + b[k + 2]) / 2
            lower, upper = (a, b) if ca <= cb else (b, a)
            m = min(min(a[k + 2], b[k + 2]), max(max(a[k], b[k]), (ca + cb) / 2))
            lower[k + 2], upper[k] = m, m
    return [a if a is not None else list(b) for a, b in zip(out, boxes)]


def overlap_groups(boxes):
    """The boxes that STILL overlap after separate(), grouped by index: each group is one crop that holds all of them, shared by every character in it.
    separate() parts two subjects standing side by side; what is left over is a pair no rectangle can part - one leaning over the other - and the only
    cut that keeps both whole is no cut at all. Measured 2026-11-28: cropping such a pair whole kept both faces, cutting it threw one face away."""
    n = len(boxes); parent = list(range(n))

    def find(x):
        while parent[x] != x: parent[x] = parent[parent[x]]; x = parent[x]
        return x

    for i in range(n):
        for j in range(i + 1, n):
            a, b = boxes[i], boxes[j]
            if a is None or b is None: continue
            if min(a[2], b[2]) - max(a[0], b[0]) > 0 and min(a[3], b[3]) - max(a[1], b[1]) > 0: parent[find(i)] = find(j)
    out = {}
    for i in range(n): out.setdefault(find(i), []).append(i)
    return [g for _, g in sorted(out.items(), key=lambda kv: min(kv[1]))]      # in the order the subjects stand, so the first member is the group's canonical character


def union(boxes):
    """The one box that holds all of `boxes`: what a group that cannot be separated is cropped to."""
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def pad_box(ok, others=(), pad=0.06):
    """`ok` (0..1 of the photo) widened by `pad` on every side so a tight box does not shave off ears, hair or a bumper - but never more than half way to the next subject's box.
    The pad is what puts a neighbour back into a box that was just separated from it, and the matting model takes everything in the crop as its subject. `others` are the OTHER boxes of the same photo, 0..1000."""
    x1, y1, x2, y2 = ok
    room = [(x2 - x1) * pad, (y2 - y1) * pad] * 2                        # left, top, right, bottom
    for o in others:
        v = _ordered(o)
        if v is None: continue
        ox1, oy1, ox2, oy2 = [c / 1000.0 for c in v]
        if min(y2, oy2) > max(y1, oy1):                                  # they share rows, so left and right is where the two subjects really stand apart
            if ox2 <= x1: room[0] = min(room[0], (x1 - ox2) / 2)
            if ox1 >= x2: room[2] = min(room[2], (ox1 - x2) / 2)
        if min(x2, ox2) > max(x1, ox1):
            if oy2 <= y1: room[1] = min(room[1], (y1 - oy2) / 2)
            if oy1 >= y2: room[3] = min(room[3], (oy1 - y2) / 2)
    return max(0.0, x1 - room[0]), max(0.0, y1 - room[1]), min(1.0, x2 + room[2]), min(1.0, y2 + room[3])


def crop(src, dst, box, pad=0.06, log=lambda m: None, others=()):
    """Cut one subject out of the user's photo. `box` is [x1,y1,x2,y2] in 0-1000 as the vision model returns it, widened by `pad` (pad_box, which keeps the widening clear of `others`, the
    photo's other subjects). An unusable box keeps the WHOLE photo as the asset: a wrong crop is worse than an uncropped one, and this path must never redraw a photographed subject."""
    pw, ph = size_of(src)
    ok = box_01(box)
    if ok is None: log(f"  the box {list(box)} is not a usable crop (out of range, reversed or far too small): the whole photo is used"); ok = (0.0, 0.0, 1.0, 1.0)
    x1, y1, x2, y2 = pad_box(ok, others, pad)
    w, h = min(pw, max(32, int((x2 - x1) * pw))), min(ph, max(32, int((y2 - y1) * ph)))
    x, y = min(int(x1 * pw), pw - w), min(int(y1 * ph), ph - h)          # the rectangle is pushed back inside the photo: ffmpeg's crop filter fails the whole job on one that runs off the edge
    _sh(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", f"crop={w}:{h}:{x}:{y}", str(dst)])
    return [w, h]


class MatteError(RuntimeError):
    """Nothing could be cut out of this picture. Never fatal: the caller falls back to the generative clean edit that matting replaced."""


MATTE_GREY = "0xBEBEBE"      # the plain light grey every asset prompt asks the model for, so a matted asset and a drawn one stand on the same background
MATTE_TIMEOUT = 120          # the GPU lock is held while this runs (it is part of the picture stage): a wedged worker must give up rather than hold the box
MIN_ALPHA = 0.01             # under 1% of the picture kept is not a subject: the model found nothing, and a near-empty asset would be copied into every shot
SAT_MAX = 14.0               # a DRAWN asset's background must be the plain GREY its prompt asked for: this is the mean colour spread of the picture's frame, ~0 for any shade of grey.
DETAIL_MAX = 1.5             # ...and flat or a smooth studio gradient, not scene content: mean difference between neighbouring pixels of that frame.
                             # Measured 2026-11-28 over 29 drawn assets: 27 were plain (sat <= 9.1, detail <= 0.84) and the two that were not are a rainbow that came back as a SKY (sat 75.2)
                             # and a wave that came back as OCEAN (detail 2.23). Both thresholds sit in open space. This replaces trying to rate rembg's own output (a "kept/ink" ratio), which
                             # was measured useless: the same tree scored 0.10 on one seed and 2.52 on another, and every subject the owner spotted by eye passed it comfortably.


def matte(cfg, src, dst, log=lambda m: None, info=None):
    """Cut the subject out of `src` for real and stand it on a plain light grey canvas of the same size, its own pixels untouched. This replaces one generative "clean" edit, which REDRAWS the
    subject: a small dark night photo has too little face detail to survive that, and a photographed woman came back as a visibly different one (measured 2026-11-28; the matte took 0.1 s on the CPU
    and the face was unmistakably hers). rembg runs out of process ([matte] python), exactly as Chatterbox does, because onnxruntime has no business in the agent's venv.
    Returns the seconds it took; raises MatteError when anything at all goes wrong, so that a failure costs the old behaviour and never the job."""
    m = cfg.get("matte") or {}
    py = os.path.expanduser(str(m.get("python") or ""))
    if not py or not Path(py).is_file(): raise MatteError(f"no matting python at {py or '[matte] python is not set'}")
    cut = dst.with_name(dst.stem + "_cut.png"); t0 = time.time()
    try: r = subprocess.run([py, "-I", str(Path(__file__).with_name("matte_worker.py")), str(src), str(cut), str(m.get("model") or "u2net")],      # -I: the worker needs nothing from this folder, which holds a config.py and a video.py
                            capture_output=True, text=True, timeout=float(m.get("timeout", MATTE_TIMEOUT)))
    except (OSError, subprocess.SubprocessError) as ex: raise MatteError(str(ex)[:120]) from ex
    if r.returncode != 0 or not cut.is_file(): raise MatteError(((r.stderr or r.stdout).strip().splitlines() or ["the worker wrote nothing"])[-1][:120])
    try:
        said = json.loads(r.stdout.strip().splitlines()[-1]); alpha = float(said["alpha"])
        if info is not None:                                             # how much subject lies on each edge (where the RECTANGLE ran through it), and the two independent measures of how much subject there is
            info.update({"alpha": alpha, "ink": float(said.get("ink") or 0.0),
                         "edges": {k: float(v) for k, v in (said.get("edges") or {}).items()},
                         "ink_edges": {k: float(v) for k, v in (said.get("ink_edges") or {}).items()}})
    except (ValueError, KeyError, IndexError, TypeError): alpha = 1.0    # unreadable chatter but a picture on disk: trust the picture, the asset check looks at it anyway
    if alpha < MIN_ALPHA: raise MatteError(f"the matte kept only {alpha * 100:.1f}% of the picture: no subject was found in it")
    w, h = size_of(cut)                                                  # the CUT's size, not the source's: a phone photo's EXIF rotation is applied when it is read
    _sh(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={MATTE_GREY}:s={w}x{h}", "-i", str(cut), "-filter_complex", "[0][1]overlay=0:0,format=rgb24", "-frames:v", "1", str(dst)])
    log(f"  matted {src.name} ({alpha * 100:.0f}% of it kept) in {time.time() - t0:.1f}s")      # flat on grey, no alpha left: every stage downstream (upload, ffmpeg sheets, the edit model) sees an ordinary picture
    return time.time() - t0


def inspect(cfg, src):
    """Measure a picture without touching it: how grey and how flat its frame is (is the background the plain one that was asked for?), and a subject mask taken as "not the background".
    No rembg - and so none of the damage rembg does to a picture that never had a background to remove. Raises MatteError like matte(), and the caller treats a failure as "cannot tell"."""
    m = cfg.get("matte") or {}
    py = os.path.expanduser(str(m.get("python") or ""))
    if not py or not Path(py).is_file(): raise MatteError(f"no matting python at {py or '[matte] python is not set'}")
    try: r = subprocess.run([py, "-I", str(Path(__file__).with_name("matte_worker.py")), str(src), "-", "--inspect"],
                            capture_output=True, text=True, timeout=float(m.get("timeout", MATTE_TIMEOUT)))
    except (OSError, subprocess.SubprocessError) as ex: raise MatteError(str(ex)[:120]) from ex
    if r.returncode != 0: raise MatteError(((r.stderr or r.stdout).strip().splitlines() or ["the worker wrote nothing"])[-1][:120])
    try: return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as ex: raise MatteError(f"the worker said {(r.stdout or '').strip()[:60]!r}") from ex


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


MAX_RATIO = 3.0      # NOT measured: a guard. Only 16:9 and its rotations have ever been rendered here, so a 1:7 crop is kept to a shape near the ones that are known to work


def fit_size(w, h, px):
    """`w`x`h` kept at ITS OWN aspect but scaled to about `px` pixels, rounded to multiples of 8. The aspect is squeezed back to MAX_RATIO first, so an extreme box cannot ask the box for a shape it has never drawn."""
    w, h = max(1.0, float(w)), max(1.0, float(h))
    if w / h > MAX_RATIO: h = w / MAX_RATIO
    elif h / w > MAX_RATIO: w = h / MAX_RATIO
    k = (float(px) / (w * h)) ** 0.5
    r8 = lambda x: max(256, int(round(x * k / 8)) * 8)
    return r8(w), r8(h)


def keyframe_size(cfg, caps, req):
    """The size a keyframe is drawn at: the job's aspect at the [edit] pixel count (1328x744 for 16:9, which is what was measured). The clip stage downscales it;
    drawing at the clip size instead cost fine detail and nothing was saved (the edit model works at about 1 MP either way)."""
    e = cfg["edit"]
    return fit_size(*caps["aspect"][req["aspect"]], int(e["width"]) * int(e["height"]))


# ---------------------------------------------------------------- the checker

CUT_OFF = "the top of a subject is cut off by the top edge"
PLACE_BAD = "the place does not match its plate"
STRANGERS = "{n} stranger(s) in the frame"
MISMATCH = "{name} does not match their reference"
NOT_SHOWN = "{name} is not shown well enough to be recognised"
ASSET_BG = "the background is not plain"
TWINNED = "the same subject appears more than once"
ASSET_CUT = "the crop ran through the subject ({sides})"
EDGE_MAX = 0.20   # share of one edge of a matted asset that may be the subject itself. Above it the crop RECTANGLE cut the subject, not the background: measured 2026-11-28 on the headless
                  # asset that made every shot invent a face - right edge 51.5%, every other edge 0.0%, while the subject beside it measured 8.5% / 0.0%. The vision model cannot see this
                  # (a headless torso is honestly "one subject on a plain background"), so it is measured in pixels instead, and it names no body part: it holds for a dog, a car or a product.
IDENTITY = (" does not match their reference", "stranger(s) in the frame", "appears more than once", "not shown well enough")      # the failures this whole path exists to prevent: the subject is not the subject, somebody else is in the shot, or one subject was drawn twice


def cost(problems):
    """How bad a candidate is, as (identity problems, all problems). Counting problems alone lets "one subject is not its reference" beat "the place is wrong plus something is cut off",
    and a frame showing the wrong dog is unusable however well it is framed, while a framing nit is a nit."""
    heavy = sum(1 for p in problems if any(s in p for s in IDENTITY))
    return heavy, len(problems)


def check_frame(cfg, refs, names, place, png, dst, notes=None):
    """Is this candidate frame usable? Returns the problems found, [] when none. A check that cannot run (ffmpeg, the model, an unreadable answer) never fails a picture: it returns no problems,
    exactly as the measured implementation did - a broken checker must not throw away good frames."""
    ask = CHECK_ASK.format(n=len(refs), names=", ".join(names) or "none", place=place or "the place of the picture above it",
                           same=", ".join(f'"{n}": true or false' for n in names) or '"none": true',
                           ident=", ".join(f'"{n}": true or false' for n in names) or '"none": true')
    try:
        sheet = check_sheet(refs, png, dst)
        o = json.loads(llm.ask_about_image(cfg["llm"], sheet.read_bytes(), ask, max_tokens=200, json_mode=True))
    except Exception: return []                                          # noqa: BLE001
    if not isinstance(o, dict): return []
    bad = []
    if o.get("place_ok") is False and notes is not None: notes.append(PLACE_BAD)      # ADVISORY, never a problem: the checker is shown the place's NAME, not its plate, so its verdict is partly a guess (the plaza frame that sat in its plate was rejected 6 times), and a retry of the same prompt cannot fix a text conflict. The writer is where the place is reconciled (director._shot_check); this only lands in the log and in verify.json.
    if o.get("cut_off") is True: bad.append(CUT_OFF)
    if o.get("twinned") is True: bad.append(TWINNED)                     # one subject drawn twice: "strangers" cannot see it, because a second copy IS one of the references
    st = o.get("strangers")
    if isinstance(st, int) and not isinstance(st, bool) and st > 0: bad.append(STRANGERS.format(n=st))
    same = o.get("same") if isinstance(o.get("same"), dict) else {}
    seen = o.get("identified") if isinstance(o.get("identified"), dict) else {}
    for nm in names:
        if same.get(nm) is False: bad.append(MISMATCH.format(name=nm))
        if seen.get(nm) is False: bad.append(NOT_SHOWN.format(name=nm))      # a frame that hides a subject gives the clip stage nothing to preserve, and it invents someone else
    return bad


ASSET_ASK = ('This single picture should show {n} - a person, an animal, a vehicle, an object, whatever kind of thing they are - {alone}on a plain even background, nothing else in it. '
             'Return JSON {{"how_many": how many subjects the picture shows, "plain": true when the background is plain and empty of everything else{m}}}.')
# "{n} subject(s)", not always one: a pair no rectangle could part is cropped WHOLE and is ONE asset of TWO subjects (separate/overlap_groups). Asking "is it alone?" of that picture
# called the second person a stranger on every run - a false identity failure, which cost() weighs heaviest and which the one edit would then retry asset_candidates times for nothing.
ASSET_MATCH = ', "matches": true when that one subject is clearly this and has everything it names: {look}'
# "how_many", not "subjects": the asset check is asked of one picture only, and it must never be confused with the photo question that returns a LIST of subjects.


def check_asset(cfg, png, name, look="", expect=1):
    """Is this asset usable as the reference every shot will copy? The problems found, [] when none. `look` is the words the director wrote for a DRAWN asset; a cropped one passes none,
    because a crop is exact by definition and only its one clean edit is asked for "one subject, plain background". `expect` is how many subjects this asset is MEANT to hold - more than
    one when a pair could not be parted by a rectangle and was cropped whole. Like check_frame, a check that cannot run never fails a picture."""
    expect = max(1, int(expect))
    ask = ASSET_ASK.format(n="one subject" if expect == 1 else f"{expect} subjects", alone="alone " if expect == 1 else "", m=ASSET_MATCH.format(look=look) if look else "")
    try: o = json.loads(llm.ask_about_image(cfg["llm"], png, ask, max_tokens=200, json_mode=True))
    except Exception: return []                                          # noqa: BLE001
    if not isinstance(o, dict): return []
    bad = []
    k = o.get("how_many")
    if isinstance(k, int) and not isinstance(k, bool):
        if k > expect: bad.append(STRANGERS.format(n=k - expect))        # a subject BEYOND the ones this asset holds IS the stranger failure, and cost() must weigh it the same way
        elif k < expect: bad.append(MISMATCH.format(name=name))          # fewer than it should hold: something in the picture is missing, as serious as the wrong subject
    if o.get("plain") is False: bad.append(ASSET_BG)                     # a nit by cost(): a busy background is inherited by every shot but is not the wrong subject
    if look and o.get("matches") is False: bad.append(MISMATCH.format(name=name))
    return bad


# ---------------------------------------------------------------- the picture stage

def _seed(job, *parts): return int(fingerprint([job.id, *parts]), 16) % 2**31


def _boxes(cfg, photo, names, log):
    """Where each subject is in the user's photo, left to right, as the local vision model sees them. [] when it cannot say: the subject then keeps their whole photo as their asset (never a redraw)."""
    try:
        o = json.loads(llm.ask_about_image(cfg["llm"], photo.read_bytes(), BOXES_ASK.format(names=", ".join(names) or "the subjects in it"), max_tokens=300, json_mode=True))
        boxes = [b for b in (o.get("boxes") or []) if isinstance(b, dict) and isinstance(b.get("box"), list) and len(b["box"]) == 4 and all(isinstance(v, (int, float)) for v in b["box"])]
    except Exception as e:                                               # noqa: BLE001
        log(f"  could not find the subjects in photo {photo.name} ({str(e)[:80]}): the whole photo is used"); return []
    boxes.sort(key=lambda b: min(b["box"][0], b["box"][2]))              # by the LEFT edge whichever corner the model put first: a reversed box sorted by its right edge put the wrong subject on the wrong character
    was = [[round(c) for c in b["box"]] for b in boxes]
    for b, nb in zip(boxes, separate([b["box"] for b in boxes], log)): b["box"] = nb
    now = [[round(c) for c in b["box"]] for b in boxes]
    log(f"  photo {photo.name}: {len(boxes)} box(es) {was}" + (f" -> {now}" if now != was else " (none overlapped)"))
    return boxes


def _crops(job, cfg, spec, d):
    """Every photographed character cut out of their photo, one subject per crop. No GPU and no drawing: a redraw of a photographed person invented a different face every time.
    Returns (the picture each character got, the ids that really were CROPPED, the ids that SHARE another character's crop -> that character) - a crop is matted afterwards, an uncropped
    whole photo is not (it may hold more than one subject). A character that shares has no picture of its own: it is composed from the one its group was cropped into."""
    photos = job.reference_paths(); out = {}; cropped = set(); share = {}; byphoto = {}
    for a in spec["characters"]:
        k = a.get("photo")
        if not k or not 1 <= k <= len(photos): continue
        byphoto.setdefault(k, []).append(a)
    for k, who in byphoto.items():
        boxes = _boxes(cfg, photos[k - 1], [a["name"] for a in who], job.log)
        bl = [b["box"] for b in boxes]
        groups = overlap_groups(bl)                                      # what separate() could not part: each group is ONE crop, shared by its characters
        gof = {i: gi for gi, g in enumerate(groups) for i in g}
        made = {}                                                        # group index -> the character whose crop the others share
        for a in who:
            p = d / f"char_{a['id']}.png"; i = int(a.get("person", 1)) - 1
            try:
                if 0 <= i < len(boxes):
                    gi = gof[i]; grp = groups[gi]
                    if gi in made:                                       # another character of this group was cropped already: they ARE the same picture, and one asset is made of them, never two
                        share[a["id"]] = made[gi][0]
                        job.log(f"  asset {a['name']}: shares one crop with {made[gi][1]} (they could not be parted without cutting one of them in half)")
                        continue
                    box = union([bl[x] for x in grp]) if len(grp) > 1 else bl[i]
                    px = crop(photos[k - 1], p, box, log=job.log, others=[bl[x] for x in range(len(bl)) if x not in grp])      # the other subjects of this photo: the pad stops short of them
                    cropped.add(a["id"]); made[gi] = (a["id"], a["name"])
                    job.log(f"  asset {a['name']}: cropped out of photo {k} ({px[0]}x{px[1]} px)" + (f", WITH the {len(grp) - 1} subject(s) it cannot be parted from" if len(grp) > 1 else "") + ", never redrawn")
                else:
                    p = photos[k - 1]; job.log(f"  asset {a['name']}: photo {k} used whole (no box for subject {i + 1} of it)")
            except (subprocess.CalledProcessError, OSError, ValueError) as ex:      # ffmpeg said no: the photo itself is still a perfectly good asset, and the job goes on
                p = photos[k - 1]; job.log(f"  asset {a['name']}: the crop of photo {k} failed ({str(ex)[:80]}); the whole photo is used")
            out[a["id"]] = p
    return out, cropped, share


def draw(job, cfg, caps, source, plate_size):
    """The asset path's whole picture stage: assets once, then one composed keyframe per shot, written to images/NN.png like any other picture so narration, clips and assembly see no difference.
    Returns the seconds the 3090 spent rendering. Called with the GPU lock already held."""
    base, c, e = cfg["comfy"]["url"], cfg["comfy"], cfg["edit"]
    comfy.edit_preflight(base, e)                                        # before a single asset is made: a missing edit model would otherwise surface only after all of them
    spec = source.assets; look = spec.get("look") or ""; clause = (cfg.get("policy") or {}).get("image_text", "")      # the no-text clause of the old path: every prompt posted below carries it
    n = job.read("plan.json")["count"]; kw, kh = keyframe_size(cfg, caps, job.state["request"])
    d = job.dir / "assets"; d.mkdir(exist_ok=True); render = 0.0
    tries = max(1, int(e.get("asset_candidates", 3)))               # a drawn asset is the reference EVERY shot copies: one weak draw (a character without their robes or glasses) was built on seven times before anything looked at it
    report = {"assets": []}                                              # the asset checks are kept beside the keyframe rows; result.json reads the numbered keys only
    progress.update(pictures_done=0, pictures_total=n)                   # the assets take minutes before the first keyframe: the live status says 0/N instead of "waiting" all that time
    paths, cropped, share = _crops(job, cfg, spec, d)                    # 1 the photographed characters: ffmpeg only

    drawn = {a["id"] for a in spec["characters"] if a["id"] not in paths and a["id"] not in share}      # 2 all the Qwen-Image work in one block: the model is read from disk once (a swap costs about 40 s)
    # a character that SHARES another's crop has no picture of its own and must never be drawn from words: its face is in the picture its group was cropped into
    for a in [x for x in spec["characters"] if x["id"] in drawn]:
        if a.get("photo"): job.log(f"  asset {a['name']}: photo {a['photo']} could not be read; drawn instead")      # should not happen: the photos are in the job folder
        words = (a.get("look") or a["name"]).strip(" .")
        pr = with_policy(CHAR_PROMPT.format(look=words, name=a["name"], style=look), clause)
        best = None
        for k in range(tries):                                           # one asset that cannot be drawn must not cost the whole video: the shots it is in are composed without it (ids below keep only what has a picture)
            try: png, s = comfy.generate_image(base, c, pr, int(e["asset_width"]), int(e["asset_height"]), _seed(job, "char", a["id"], *([k] if k else []))); render += s      # draw 1 keeps the seed it always had; a redraw is the same words with a new one
            except (comfy.ComfyError, OSError) as ex:
                job.log(f"  asset {a['name']}: could not be drawn ({str(ex)[:80]})" + ("" if best else "; the shots they are in are composed without them")); break
            # A DRAWN asset is matted exactly as a photographed one is, so that BOTH paths hand downstream the same kind of thing: one subject, whole, on flat grey, hard edged.
            # Until this existed a drawn subject arrived as a soft-background portrait CROPPED AT THE THIGH (measured 2026-11-28: bottom edge 97.5% and 65.6% on two runs, against 0.0%
            # for a matted photo), although CHAR_PROMPT asks for "the whole of it in view and nothing cut off" - nothing checked it. Composing from a half figure is not placing a subject,
            # it is inventing a body, and that is where the second Harry Potter came from.
            # A drawn subject is NOT matted. Its background is the plain grey its own prompt asked for, so there is nothing to remove and rembg can only subtract - measured over 29 drawn
            # assets on 2026-11-28, it deleted thin structure, welded a hard halo onto soft structure, and bit chunks out of subjects whose colour matched the background. What IS needed
            # of it - was the subject cut off by its own frame, and is the background really plain - is measured instead, deterministically and without a model (filmset.inspect).
            raw = d / f"char_{a['id']}_draw.png"; raw.write_bytes(png); use = png
            edges = {}; cut = []
            try: m = inspect(cfg, raw)
            except Exception as ex:                                      # noqa: BLE001  cannot tell: the drawn picture is used exactly as before any of this existed
                job.log(f"  asset {a['name']}: the drawn picture could not be measured ({str(ex)[:80]}); it is used as it was drawn")
            else:
                edges = m.get("ink_edges") or {}                         # measured on the picture AS DRAWN, before it is tightened below: afterwards the subject is meant to reach the edges
                side = sorted((x for x, v in edges.items() if v > EDGE_MAX), key=lambda x: -edges[x])
                if side: cut = [ASSET_CUT.format(sides=", ".join(f"{x} {edges[x] * 100:.0f}%" for x in side))]
                if float(m.get("sat") or 0) > SAT_MAX or float(m.get("detail") or 0) > DETAIL_MAX:      # it drew a scene instead of the plain grey it was asked for: a rainbow came back as a SKY
                    cut.append(ASSET_BG)                                 # the same problem the vision model's "plain" answer raises, but measured - and a redraw is the cure, never matting it away
                if not cut and m.get("ink_box"):
                    # TIGHTEN to the subject, with the same 6% pad a photographed crop gets. The margin was only ever a drawing aid - it is what stops the model cutting the subject off -
                    # and keeping it would hand the compose step two references at quite different scales: a photo asset is about half subject (measured: 51.4% and 52.3%), a drawn one a
                    # third to a tenth of that (Maya 31%, the jet 3.9%, the glasses 1.8%). Cropping removes only background, so at worst this is neutral.
                    try:
                        tight = d / f"char_{a['id']}.png"
                        px = crop(raw, tight, m["ink_box"], log=lambda _m: None)
                        use = tight.read_bytes()
                        job.log(f"  asset {a['name']}: cropped to the subject ({px[0]}x{px[1]} px), the margin it was drawn with is gone")
                    except (subprocess.CalledProcessError, OSError, ValueError) as ex:
                        job.log(f"  asset {a['name']}: could not be cropped to the subject ({str(ex)[:60]}); it is used as drawn")
            bad = check_asset(cfg, use, a["name"], words) + cut          # checked against the words the DIRECTOR wrote for it, before a single shot is composed on it
            report["assets"].append({"asset": a["name"], "kind": "drawn", "attempt": k + 1, "ok": not bad, "problems": bad, **({"edges": edges} if edges else {})})
            job.log(f"  asset {a['name']}: drawn alone in {s:.1f}s" + (f" (draw {k + 1})" if k else "")
                    + (": clean" if not bad else ": " + "; ".join(bad)[:150] + (", drawn again" if k + 1 < tries else "")))
            if best is None or cost(bad) < cost(best[1]): best = (use, bad, k + 1, edges)
            if not bad: break
        if best is None: continue
        p = d / f"char_{a['id']}.png"; p.write_bytes(best[0]); paths[a["id"]] = p
        if best[1]: job.log(f"  asset {a['name']}: kept draw {best[2]} of {tries} with " + "; ".join(best[1])[:150])      # no draw was clean: the best one is still the reference, and the log says what is wrong with it
        report["assets"].append({"asset": a["name"], "kind": "drawn", "attempt": best[2], "ok": not best[1], "problems": best[1], "kept": True, **({"edges": best[3]} if best[3] else {})})
    for pl in spec["places"]:
        pr = with_policy(PLATE_PROMPT.format(plate=pl["plate"], style=look), clause)
        try:                                                             # a plate that fails leaves its shots with no Picture 1: they are composed with the place in WORDS instead (compose_prompt), never abandoned
            png, s = comfy.generate_image(base, c, pr, *plate_size, _seed(job, "plate", pl["id"])); render += s
            p = d / f"plate_{pl['id']}.png"; p.write_bytes(png); paths[f"place:{pl['id']}"] = p; job.log(f"  plate {pl['name']}: drawn empty in {s:.1f}s")
        except (comfy.ComfyError, OSError) as ex:
            job.log(f"  plate {pl['name']}: could not be drawn ({str(ex)[:80]}); its shots name the place in words instead")

    for a in spec["characters"]:                                         # 3 the matte of each crop, then all the Qwen-Image-Edit work: what the request adds, then the keyframes
        if a["id"] not in paths or a["id"] in drawn: continue
        add = (a.get("add") or "").strip(" ."); matted = False; cutbad = []; edges = {}
        holds = 1 + sum(1 for v in share.values() if v == a["id"])       # a shared crop holds its whole group: asking "is it alone?" of it would call everyone else in it a stranger
        if a["id"] in cropped:                                           # a CROPPED subject is MATTED, never generatively cleaned: the clean edit redraws it, and a small dark photo came back as a different person
            mp = d / f"char_{a['id']}_matte.png"; info = {}
            try: s = matte(cfg, paths[a["id"]], mp, job.log, info)
            except Exception as ex:                                      # noqa: BLE001  whatever went wrong (the venv, the model, ffmpeg, an odd answer), the generative clean still works and the job goes on - exactly as the checks here swallow their own failures
                job.log(f"  asset {a['name']}: matting failed ({str(ex)[:100]}); the background is cleaned by the model instead")
            else:
                paths[a["id"]] = mp; matted = True; edges = info.get("edges") or {}
                side = sorted((k for k, v in edges.items() if v > EDGE_MAX), key=lambda k: -edges[k])      # the subject lies along an edge: the crop RECTANGLE cut it there, and no vision model can see that
                if side: cutbad = [ASSET_CUT.format(sides=", ".join(f"{k} {edges[k] * 100:.0f}%" for k in side))]
                job.log(f"  asset {a['name']}: matted in {s:.1f}s, pixels untouched" + (f"; one edit follows for what the request adds ({add})" if add else ""))
                if cutbad: job.log(f"  asset {a['name']}: PROBLEM - {cutbad[0]}: every shot built on it will invent whatever the crop took off")      # said out loud: this is the failure that shipped silently as 7 of 7 clean on 2026-11-28
                if not add:                                              # nothing to add, so the matte IS the asset: checked like every other asset, but never made again - rembg is deterministic and the generative clean is what this replaces
                    bad = check_asset(cfg, mp.read_bytes(), a["name"], expect=holds) + cutbad
                    report["assets"].append({"asset": a["name"], "kind": "matte", "attempt": 1, "ok": not bad, "problems": bad, "kept": True, **({"edges": edges} if edges else {})})
                    if bad: job.log(f"  asset {a['name']}: the matte is kept anyway with " + "; ".join(bad)[:150])      # the alternative is the redraw this replaced; a messy matte means the crop held two subjects
                    continue
        try:
            cw, ch = fit_size(*size_of(paths[a["id"]]), int(e["width"]) * int(e["height"]))      # the CROP's own aspect at the edit model's pixel count (~1 MP): the keyframe size squashed a standing subject into a landscape frame, and a drawn asset (portrait) and a cleaned one then looked nothing alike
            raw = comfy.upload(base, paths[a["id"]].read_bytes(), f"{job.id[:24]}_raw_{a['id']}.png")
        except (comfy.ComfyError, OSError, subprocess.CalledProcessError) as ex:
            job.log(f"  asset {a['name']}: the one edit failed ({str(ex)[:80]}); the picture it already has is used"); continue      # the matte, or the plain crop when there is none
        best = None
        did = "what the request adds, put on" if matted else "background cleaned"      # on a matted asset there is no background left to clean: this edit is only the addition
        for k in range(tries):                                           # the subject itself is never redrawn - a redraw invents a different face - but this ONE edit may be done again: it is an edit of the same picture, not a new subject
            try: png, s = comfy.edit_image(base, e, with_policy(clean_prompt(add), clause), [raw], _seed(job, "clean", a["id"], *([k] if k else [])), cw, ch, c["timeout"]); render += s
            except (comfy.ComfyError, OSError) as ex:
                job.log(f"  asset {a['name']}: the one edit failed ({str(ex)[:80]})" + ("" if best else "; the picture it already has is used")); break
            bad = check_asset(cfg, png, a["name"], expect=holds) + cutbad              # no words: the subject is the user's own, so only "one subject on a plain background" is asked of it - plus what the crop itself cut off, which no edit can put back
            report["assets"].append({"asset": a["name"], "kind": "clean", "attempt": k + 1, "ok": not bad, "problems": bad, **({"edges": edges} if edges else {})})
            job.log(f"  asset {a['name']}: {did} in {s:.1f}s" + (f" (edit {k + 1})" if k else "") + (f" ({add})" if add else "")
                    + ("" if not bad else ": " + "; ".join(bad)[:150] + (", edited again" if k + 1 < tries else "")))
            if best is None or cost(bad) < cost(best[1]): best = (png, bad, k + 1)
            if not bad: break
        if best is None: continue
        p = d / f"char_{a['id']}_clean.png"; p.write_bytes(best[0]); paths[a["id"]] = p
        if best[1]: job.log(f"  asset {a['name']}: kept edit {best[2]} of {tries} with " + "; ".join(best[1])[:150])
        report["assets"].append({"asset": a["name"], "kind": "clean", "attempt": best[2], "ok": not best[1], "problems": best[1], "kept": True})

    up = {k: comfy.upload(base, p.read_bytes(), f"{job.id[:24]}_{k}.png") for k, p in paths.items() if not k.startswith("place:")}      # the plates go up cropped to a framing, below; the job id keeps the shared box's input folder apart
    names = {a["id"]: a["name"] for a in spec["characters"]}; looks = {a["id"]: a.get("look") or "" for a in spec["characters"]}
    pinned = {}      # {the set of subjects in a shot: the order the FIRST shot holding that same set was composed in}. Filled as the shots arrive, because they are streamed while the director is still writing.
    places = {p["id"]: p for p in spec["places"]}
    kept = {"clean": 0, "simplified": 0, "problems": 0}
    for i, x in source.items():
        f = x.get("film") or {}; pid = f.get("place") or (spec["places"][0]["id"] if spec["places"] else "")
        ids = [w for w in (f.get("who") or []) if w in paths or w in share][:max_in_shot(cfg)]; fr = f.get("framing", "medium")
        order = list(pinned.setdefault(frozenset(ids), list(ids)))      # the SLOT order: the edit model lays subjects out in Picture order, so whatever decides this has a say in left and right.
        # The FIRST shot that composed this exact set of subjects fixes the order every later shot of the same set reuses. `ids` itself is the director's own order and is NEVER sorted: it is
        # speaker-first, so a shot about the second subject lists them first, which is why two anchors swapped sides from shot to shot (measured 7 of 7 on job 20261128-211438 - the owner:
        # "both the news readers changed positions"). The words cannot fix that: shot 3 of that job said "sits on the right side" and she came out on the left.
        # Why the pair's own first shot and NOT the cast order, which was the obvious key and was tried first: pinning to the cast REVERSED a video whose director was already consistent.
        # Measured 2026-11-29 on job 20261128-164736 (Leo and Harry, same assets, same plate, same seed, only the slot order changed): as shipped, Harry left in 4 of 4 shots; sorted by cast,
        # 1 shot unchanged, 2 flipped and shot 7 came back with TWO HARRY POTTERS and no Leo. This key changes a shot only when it disagrees with the pair's OWN earlier shot, so a video that
        # was already consistent is left alone entirely - 22 shots over every job on disk, against 34 for the cast order, and that job is not among them.
        # The cut above must stay BEFORE this line: sorting first would change WHICH TWO subjects a three-subject shot keeps.
        key = f"plate:{pid}:{fr}"
        if key not in up and f"place:{pid}" in paths:                    # one cropped plate per (place, framing), made and uploaded once
            pp = plate_for(paths[f"place:{pid}"], d / f"plate_{pid}_{fr}.png", fr)
            up[key] = comfy.upload(base, pp.read_bytes(), f"{job.id[:24]}_plate_{pid}_{fr}.png")
        place_name = (places.get(pid) or {}).get("name", "")
        slots, labels = ([up[key]], ["the place"]) if key in up else ([], [])      # built from ONE list: labels that always started with "the place" named a character the place whenever a plate was missing, and shifted every subject a slot
        used = []                                                        # the ASSETS this shot composes from: characters that share one crop are one picture and must take one slot, not the same picture twice
        for w in order:
            cw = share.get(w, w)
            if cw in used or cw not in up: continue
            used.append(cw); slots.append(up[cw])
            mates = [names[x] for x in order if share.get(x, x) == cw]
            labels.append(" and ".join(mates) if len(mates) > 1 else subject_label(names[cw], looks.get(cw)))      # a shared slot is NAMED for everyone in it and described for no one: what they are is in the picture
        if not slots: raise comfy.ComfyError(f"keyframe {i} has neither a plate nor a subject to compose from")      # nothing to connect: an edit graph with no pictures is not a composition
        if len(used) > 1:                                                # the order the pictures were really CONNECTED in, which is what decides the layout: direction.json only shows the director's order, which this deliberately leaves alone
            job.log(f"  keyframe {i}: subjects in slot order {', '.join(names[w] for w in order)}" + ("" if list(order) == list(ids) else f" (the shot named them {', '.join(names[w] for w in ids)}; the order of their first shot together is kept)"))
        prompt = with_policy(compose_prompt(labels, [names[w] for w in order], f.get("action", ""), fr, look, plate_words="" if key in up else place_name), clause)      # the names are read in the same order as the pictures, so the sentence and the slots agree
        refs = [paths[c] for c in used]
        rows = []; best = None; t0 = time.time()
        for a_i in range(max(1, int(e.get("candidates", 5)))):
            try: png, s = comfy.edit_image(base, e, prompt, slots, _seed(job, "key", i, a_i), kw, kh, c["timeout"])
            except comfy.ComfyError as ex:
                rows.append({"attempt": a_i + 1, "ok": False, "problems": [str(ex)[:120]]}); job.log(f"  keyframe {i}: candidate {a_i + 1} failed ({str(ex)[:80]})"); continue
            render += s; t1 = time.time()
            notes = []; bad = check_frame(cfg, refs, [names[w] for w in order], place_name, png, d / f"check{i:02d}_{a_i + 1}.png", notes)      # `refs` is built in slot order, so the names are read in slot order too      # one sheet per CANDIDATE: one per shot overwrote itself and the evidence for every rejected frame was gone
            rows.append({"attempt": a_i + 1, "ok": not bad, "problems": bad, **({"notes": notes} if notes else {}), "check_secs": round(time.time() - t1, 1)})
            if best is None or cost(bad) < cost(best[1]): best = (png, bad, a_i + 1)
            if not bad: break
        if best is None: raise comfy.ComfyError(f"no candidate of keyframe {i} could be composed")
        png, bad, att = best
        if any(att == r.get("attempt") and r.get("notes") for r in rows): job.log(f"  keyframe {i}: the place check says the frame does not match its plate (advisory: no retry, see the picture)")
        nc = len(rows); simple = None; tried = False                     # nc is the candidates REALLY rendered: the row repeated for the kept one made the log say "from 6 candidate(s)" of 5 (the shot that went out wrong on 2026-11-28)
        if cost(bad)[0]:                                                 # EVERY candidate has an identity problem (not its reference, or a stranger). Most of those are several subjects confused with
            scan = [c for c in dict.fromkeys(share.get(w, w) for w in ids) if c in used][:1]      # each other, so the last attempt keeps only ONE ASSET (whatever it holds: a shared crop is one picture of several subjects and cannot be split) and asks for a plain action instead of this moment's
            # That one asset is chosen by the DIRECTOR's order, never by the slot order above: `ids` is speaker-first, so its head is the subject this shot is actually about. Reading `used[:1]`
            # here instead would hand the retry whoever comes first in the CAST, and a failed shot about the second-named subject would be republished showing only the first one.
            snames = [names[x] for x in order if scan and share.get(x, x) == scan[0]]
            sslots = ([up[key]] if key in up else []) + [up[c] for c in scan]
            if sslots:                                                   # with neither a plate nor a subject there is nothing to compose from, exactly as above
                slabels = (["the place"] if key in up else []) + ([" and ".join(snames) if len(snames) > 1 else subject_label(names[scan[0]], looks.get(scan[0]))] if scan else [])
                sp = with_policy(compose_prompt(slabels, snames, SIMPLE_ACTION, fr, look, plate_words="" if key in up else place_name), clause)
                try:
                    spng, s = comfy.edit_image(base, e, sp, sslots, _seed(job, "key", i, "simple"), kw, kh, c["timeout"]); render += s
                    sbad = check_frame(cfg, [paths[c] for c in scan], snames, place_name, spng, d / f"check{i:02d}_simple.png")
                    rows.append({"attempt": len(rows) + 1, "ok": not sbad, "problems": sbad, "simplified": True}); tried = True
                    if not sbad: simple = spng
                    job.log(f"  keyframe {i}: every candidate had an identity problem; the simplified attempt ({len(snames)} subject(s), a plain action) is " + ("clean" if not sbad else "no better: " + "; ".join(sbad)[:120]))
                except comfy.ComfyError as ex:
                    rows.append({"attempt": len(rows) + 1, "ok": False, "problems": [str(ex)[:120]], "simplified": True}); tried = True; job.log(f"  keyframe {i}: the simplified attempt failed ({str(ex)[:80]})")
        if simple is not None: png, bad, att = simple, [], rows[-1]["attempt"]
        (job.dir / "images" / f"{i:02d}.png").write_bytes(png)
        if bad or simple is not None:                                    # result.json reads the LAST row: it must be the picture that was kept, and say so when it was published with problems
            if rows[-1]["attempt"] != att: rows.append({"attempt": att, "ok": not bad, "problems": bad, **({"notes": r0["notes"]} if (r0 := next((r for r in rows if r.get("attempt") == att and r.get("notes")), None)) else {})})
            rows[-1]["kept"] = True
            if bad: rows[-1]["published_with_problems"] = True           # nothing clean was composed and this went out anyway: visible in verify.json afterwards, not only in the log
        report[str(i)] = rows
        kept["simplified" if simple is not None else ("problems" if bad else "clean")] += 1
        job.log(f"  keyframe {i}/{n} in {time.time() - t0:.1f}s from {nc} candidate(s)" + (" + 1 simplified: " if tried else ": ")
                + ("simplified to " + (", ".join(snames) or "the place alone") if simple is not None else "clean" if not bad else "PUBLISHED WITH PROBLEMS: " + "; ".join(bad)[:150]))
        progress.update(pictures_done=i, pictures_total=n)
    job.log(f"  {sum(kept.values())} keyframe(s): {kept['clean']} clean, {kept['simplified']} simplified, {kept['problems']} published with problems")
    job.write("verify.json", report)
    return render
