"""The director: turns a generic request into a fully specified plan before anything is rendered. The local writer runs WITHOUT thinking mode, so the thinking is done in separate steps, each a
normal call that writes its reasoning into JSON the next step reads:
  1 analyze  : what the request needs, the rules the pictures must obey, which details it leaves open, and the list of shots (more web searches if the material has too few).
  2 decide   : a concrete value for every open detail, plus one style bible for the whole set.
  3 shots    : one call per shot (each sees the earlier shots): which rules apply, a scene spec, caption, motion and narration.
  4 compile  : plain code turns the specs into image prompts, the style line and the video storyboard.
One plan feeds both the pictures and the video; nothing here is specific to a topic. Output: direction.json (the plan), items.json (pictures + captions), and video/storyboard.json."""
import collections
import json
import re
import time

from . import comfy, llm, music, research, video, voices
from . import progress
from .guard import cut as _cut, cut_clause
from . import compose

SCENE = ("subject", "setting", "colors")      # subject: who/what + action (+ positions and facing when they matter); setting: where + framing; colors: key colors + light
HEX = re.compile(r"\s*\(?#[0-9A-Fa-f]{6}\)?")
LABEL = re.compile(r"\b[Ss]hot \d+\s*[:\-\u2013]\s*")
NONE = re.compile(r"^\s*(n/?a|none|not applicable|-)\s*\.?\s*$", re.I)


def _facts(res): return "\n\n".join(f"[{r['question'][:80]}]\n{r['text']}" for r in res) or "(no web research was needed)"


def _s(o, k): return isinstance(o.get(k), str) and bool(o[k].strip())


def _as_list(o, *keys):
    """The model often answers a list field as an object ({"lighting": "...", ...}). Same content, so turn it into the list of "key: value" lines instead of rejecting the whole reply
    (a rejected reply costs ~28 s: the correction round trip drops the other fields and needs a third call)."""
    for k in keys:
        if isinstance(o.get(k), dict): o[k] = [f"{a}: {b}" for a, b in o[k].items()]


CHAR_CAP = 110       # most characters of one character's appearance line (the budget can make it shorter, see char_cap)
STYLE_MIN = 30       # characters the style's look keeps when the people's text and the scene need the room (the rest of the style is dropped first)
SCENE_MIN = 130      # characters a shot's own scene (action, setting, colors) must keep after the cast lines are added


REF_CLAUSE = "Only the people come from the references."      # short on purpose: the photos give the people, never the scene
PORTRAIT_CLAUSE = "Only the subjects come from the references; their pose and the camera angle follow the scene."           # for a subject drawn once as a portrait (not a user's photo)
REF_TAG = " (right in reference image 1)"                          # the longest tag after a photo person's name in a picture prompt


def ref_clause(cast, ids):
    """The short sentence that says what the reference photos give: "Only the people come from the references." when every one of them is a person (as always); otherwise it names what they are ("Only the car comes from the references.")."""
    by_id = {c["id"]: c for c in cast}; kinds = [by_id[i] for i in ids if i in by_id and by_id[i].get("photo") and by_id[i].get("photos")]
    if not kinds: return ""
    if any(c.get("portrait") for c in kinds): return PORTRAIT_CLAUSE
    if all(c.get("kind", "person") == "person" for c in kinds): return REF_CLAUSE
    nouns = list(dict.fromkeys(("people" if c.get("kind", "person") == "person" else (c.get("what") or c["name"]).lower()) for c in kinds))
    return "Only the " + " and ".join(nouns) + (" comes" if len(nouns) == 1 and nouns[0] != "people" else " come") + " from the references."


def focus_check(job, cfg, p, req, an, n):
    """What the big analysis missed on some requests, asked once more in a short call and only for the parts still empty: a fixed set (one unchanging place) and who speaks (a person shown on screen, or a gender the request names).
    A narrator may carry "character": the id of the person drawn who speaks, so that the cast is written with the same gender. A failed or empty answer changes nothing."""
    want_set = not an.get("set") and fixed_set_on(cfg, n); want_nar = bool(req.get("video")) and p.get("narrated", True) and not an.get("narrators")
    if not (want_set or want_nar): return
    ask_set = fixed_set_on(cfg, n)                                               # both questions go in one call whenever either is wanted: the voice question is answered better next to the set question (measured); a set the analysis already found is kept
    parts = (SET_FOCUS if (want_set or (want_nar and ask_set)) else "") + (NARRATORS_FOCUS if want_nar else "")
    chars = [{"id": c["id"], "name": c["name"], "role": c["role"]} for c in an.get("characters") or []]
    def check(o):
        if not isinstance(o, dict): return "answer with a JSON object"
        if "set" in o and not isinstance(o["set"], str): return "set must be a text (empty when there is none)"
        if "narrators" in o and not isinstance(o["narrators"], list): return "narrators must be a list (empty when there is none)"
        return None
    try:
        o = llm.ask_json(cfg["llm"], "You check what a video request leaves open.", f"Request: {req['query']}\nCharacters the pictures follow: {json.dumps(chars, ensure_ascii=False)}\n\nReturn JSON with these fields: " + parts.strip(", ") + ".", temperature=0.0, max_tokens=800, check=check)
    except llm.LLMError as e:
        job.log(f"  focused check skipped: {str(e)[:100]}"); return
    if want_set and isinstance(o.get("set"), str) and o["set"].strip():
        an["set"] = " ".join(o["set"].split())[:300]; job.log("  fixed set found by the focused check")
    if want_nar:
        nars = voices.norm_narrators(o.get("narrators"))
        if nars: an["narrators"] = nars; job.log("  narrators found by the focused check: " + ", ".join(f"{x['label']} ({x['gender']})" for x in nars))


def fixed_set_on(cfg, n):
    """Whether the director is asked for a fixed set: [pipeline] fixed_set (default on), at least two pictures, and the qwen-image-21 backend on the 3090 (the only one that takes reference pictures)."""
    pc = cfg.get("pipeline") or {}
    return bool(pc.get("fixed_set", True)) and n >= 2 and cfg["image"]["backend"] == "comfy" and comfy.backend(cfg["comfy"]) == "qwen-image-21"


def set_master(cfg, an, dec, taken, n):
    """The place drawn once, empty, before any shot: a reference entry like a portrait (numbered after the user's photos and the portraits: `taken` is how many numbers are used) or None when the piece has no fixed set."""
    if not an.get("set") or not fixed_set_on(cfg, n): return None
    look = portrait_look(dec["style"].get("look", ""))
    return {"number": taken + 1, "id": "set", "name": "the set", "set": True,
            "prompt": f"{an['set'].rstrip('. ')}. No people, any screens are switched off. Seen from a fixed camera, soft even light, sharp focus" + (f", {look}" if look else "")}


PREV_REF = ("Reference image {k} is the previous moment of this same scene: keep its place, background, characters, their clothes and sizes, the light and the layout exactly; "
            "change only what this description says.")      # [director] picture_chain (owner 2026-11-26): every picture is drawn from the one before it in the same place


def picture_chain(cfg, req):
    """[director] picture_chain (take quality, videos with a storyline): a shot in the same storyline place as the shot before is drawn from that shot's final picture (one more reference),
    with only the photographed people's own photos besides it; drawn portraits and the place picture are left out (the previous picture already carries them)."""
    return bool(req.get("video")) and video.take_quality(cfg) and bool((cfg.get("director") or {}).get("picture_chain", False))


def with_set(order, clause, set_no, max_refs=2, what="room"):
    """What a shot's reference list and clause become when the piece has a fixed set: the room is the last reference of the picture ("reference image k"), added only while the measured cap of two references per picture allows it.
    Returns (references to send, clause); unchanged when there is no set or no room for it."""
    if not set_no or len(order) >= max_refs: return order, clause
    k = len(order) + 1; room = (f"Reference image {k} is the room: keep its layout, desk and furniture; any screens or boards in it show what the scene describes." if what == "room" else
                                f"Reference image {k} is the place: keep its layout and landmarks exactly; only the camera and the subjects change.")
    return order + [set_no], (clause + " " + room if clause else room)


def picture_expect(by_id, ids, setting, wears=False):
    """What the narrow picture check looks for in a picture that carries reference images: the place (the first part of the setting) and each recurring subject in it (their name and a few words of their look)."""
    items = compose.items_of(setting); place = " ".join((items[0] if items else setting).split())[:160]
    subs = [{"name": by_id[i]["name"], "look": " ".join(by_id[i].get("appearance", "").split()[:8]), **({"wears": " ".join(by_id[i].get("appearance", "").split())[:300]} if wears and by_id[i].get("appearance") else {})} for i in ids if i in by_id]       # take quality: the whole look is checked (2026-11-27: gloves in the prompt, bare hands in 3 of 4 pictures)
    return {"place": place, **({"subjects": subs} if subs else {})}


def clean_references(cfg, req, an, subjects):
    """An attached photo carries its whole room into the pictures (the picture model takes it as the canvas and no sentence overrides it). For a photo that shows only animals or things (never a person: their faces must not drift),
    the picture stage first redraws them alone on a plain background, with the photo as the reference, and that picture replaces the photo for every shot (same number). Returns [{number, prompt}]; [] when switched off
    ([pipeline] clean_references), when pictures are not drawn by the qwen-image-21 backend on the 3090, or when no such photo is used by a character."""
    pc = cfg.get("pipeline") or {}
    if not pc.get("clean_references", True) or not req.get("references") or cfg["image"]["backend"] != "comfy" or comfy.backend(cfg["comfy"]) != "qwen-image-21": return []
    used = {k for c in an.get("characters") or [] for k in c.get("photos") or []}; out = []
    for k, subs in enumerate(subjects, 1):
        if k not in used or not subs or not all(x.get("kind") in ("animal", "object") for x in subs): continue
        what = [x.get("what") or x["kind"] for x in subs]; who = "; ".join(f"{w}: {x['look']}".rstrip(": ") for w, x in zip(what, subs))
        many = len(subs) > 1
        out.append({"number": k, "prompt": f"{who}. Only the {' and the '.join(what)} {'come' if many else 'comes'} from reference image 1, redrawn alone. Plain neutral studio background, "
                                           + ("side by side with space between them, " if many else "centered, ") + "in a relaxed three-quarter view, framed close enough to show the face or main details, soft even light, sharp focus"})
    return out


def portrait_subjects(cfg, req, an, dec, n):
    """Subjects that have no photo and recur (two or more shots) are drawn ONCE as a neutral portrait, and every later picture that shows them gets that portrait as its reference, through the same path as a user's photos:
    the cast entry is marked like a photo subject (photo, photos = [its number], portrait) and the numbers continue after the user's photos. Returns the portraits to draw, [{number, id, name, prompt}]; [] when switched off
    ([pipeline] subject_portraits), when pictures are not drawn by the qwen-image-21 backend on the 3090, or when nobody recurs. A user's photo people are never touched."""
    pc = cfg.get("pipeline") or {}
    if not pc.get("subject_portraits", True) or cfg["image"]["backend"] != "comfy" or comfy.backend(cfg["comfy"]) != "qwen-image-21": return []
    uses = collections.Counter(i for sh in an.get("shot_list", [])[:n] for i in (sh.get("characters") or []))
    cand = [c for c in dec.get("cast") or [] if not c.get("photo") and uses[c["id"]] >= 2 and c.get("appearance")]
    cand = sorted(cand, key=lambda c: -uses[c["id"]])[:max(0, int(pc.get("max_portraits", 4)))]
    sheet = pc.get("portrait_layout", "separate") == "sheet"
    per = min(3, max(1, int(pc.get("sheet_subjects", 2)))) if sheet else 1       # "sheet": several subjects side by side in ONE reference picture; "separate": one plain portrait each
    out, look = [], dec["style"].get("look", "")
    for n, i in enumerate(range(0, len(cand), per), len(req.get("references") or []) + 1):
        grp = cand[i:i + per]
        for c, where in zip(grp, SIDES[len(grp)]): c.update(photo=True, photos=[n], pointers={n: where}, looks={n: c["appearance"]}, portrait=True)             # like two people in one photo: a pointer says who is where
        out.append({"number": n, "id": grp[0]["id"], "ids": [c["id"] for c in grp], "name": " and ".join(c["name"] for c in grp), "names": [c["name"] for c in grp],
                    "prompt": sheet_prompt(grp, look) if len(grp) > 1 else portrait_prompt(grp[0], look), **({"sheet": True} if len(grp) > 1 else {})})
    return out


BLUR = re.compile(r"\s*\b(?:(?:with|and)\s+)?(?:motion[- ]?blur(?:red)?|blurred|blur)\b", re.I)


def portrait_look(look):
    """The video's look without blur words: a reference picture must be sharp (a style such as "photorealism with motion blur" belongs to the action shots, and a blurred reference is copied into them)."""
    t = re.sub(r"\s+", " ", BLUR.sub("", look or "")).strip(" ,;")
    return re.sub(r"\s+(?:with|and)$", "", t).strip(" ,;")


def portrait_prompt(c, look=""):
    """The subject's own words (the same ones every shot uses) on a plain background, facing the camera and sharp, in the video's look: nothing of a scene that could leak into later pictures. The framing fits any subject (a person, an animal, a car): close enough to see the face or the main details."""
    look = portrait_look(look)
    return f"{c['name']}: {c['appearance'].strip().rstrip('.')}. Plain neutral studio background, centered, in a relaxed three-quarter view turned slightly toward the camera, framed close enough to show their face or main details, soft even light, sharp focus" + (f", {look}" if look else "")


SIDES = {1: ("",), 2: ("left", "right"), 3: ("left", "center", "right")}       # where each subject is on a sheet: the pointer, like "left" for two people in one photo


def sheet_prompt(subs, look=""):
    """Several subjects side by side in ONE reference picture (each is then found by its side, like two people in one photo): their own words, their places, a relaxed three-quarter view."""
    look = portrait_look(look); sides = SIDES[len(subs)]
    who = " ".join(f"{c['name']}: {c['appearance'].strip().rstrip('.')}." for c in subs)
    where = ", ".join(f"{c['name']} on the {s}" for c, s in zip(subs[:-1], sides)) + f" and {subs[-1]['name']} on the {sides[-1]}"
    return (f"{who} Side by side: {where}, each fully visible with space between them. Plain neutral studio background, each in a relaxed three-quarter view turned slightly toward the camera, "
            "framed close enough to show their face or main details, soft even light, sharp focus" + (f", {look}" if look else ""))


def ref_label(name, number, pointer=""):
    """How a person who has a photo is named in a picture prompt: the name and where to find them ("left in reference image 2"; the pointer is empty when they are alone in the photo)."""
    name = re.sub(r"^the\s+", "", name.strip(), flags=re.I) or name                    # "The Husband" -> "Husband": every character counts in a 500-character prompt
    return name[:1].upper() + name[1:] + f" ({pointer + ' in ' if pointer else ''}reference image {number})"


def _pointer(subs, j):
    """Where subject j (0-based) is in a photo that shows several: their place (left, right, center), or a few words of their look when two share a place. Empty when they are alone."""
    if len(subs) <= 1: return ""
    at = subs[j].get("at", ""); same = [x for x in subs if x.get("at", "") == at]
    return at if at in ("left", "center", "right") and len(same) == 1 else " ".join(subs[j].get("look", "").split()[:4])


def subject_ids(raw, subjects):
    """The subject ids a character names in `in`, whatever shape the model wrote them in: "1.2", 1.2 (a float), "1-2", " 1.2 ". A bare photo number ("1", 1) means the one subject of that photo when the photo shows exactly one, and is not guessed otherwise.
    Returns (valid ids in order, the entries that could not be understood)."""
    good, bad = [], []
    for x in (raw if isinstance(raw, list) else []):
        t = str(x).strip(); m = re.fullmatch(r"(\d+)\s*[.\-_:]\s*(\d+)", t); k, j = (int(m.group(1)), int(m.group(2))) if m else (None, None)
        if m and j == 0 or re.fullmatch(r"\d+", t):                          # "1", 1 and 1.0 all mean the photo, not a subject
            k = int(m.group(1)) if m else int(t); j = 1 if 1 <= k <= len(subjects) and len(subjects[k - 1]) == 1 else None
        if k and j and 1 <= k <= len(subjects) and 1 <= j <= len(subjects[k - 1]): good.append(f"{k}.{j}")
        else: bad.append(t)
    return list(dict.fromkeys(good)), bad


def _auto_link(chars, subjects):
    """When the model tied no character to any photo subject (it often ignores the ask), tie them in code, only the clear cases: a character and a photo subject that share words (name, role or id against the photo's name and look), or the one character left for the one subject left."""
    free = [f"{k}.{j}" for k, subs in enumerate(subjects, 1) for j in range(1, len(subs) + 1)]
    if not free or not chars or any(c["in"] for c in chars): return
    def mine(c): return compose.words(f"{c['name']} {c['role']} {c['id'].replace('_', ' ')}")
    def shown(i): k, j = map(int, i.split(".")); s = subjects[k - 1][j - 1]; return compose.words(f"{s.get('what', '')} {s.get('look', '')}")
    loose = list(chars)
    for c in list(loose):
        score = {i: len(mine(c) & shown(i)) for i in free}; best = max(score.values())
        tops = [i for i, v in score.items() if v == best]
        if best > 0 and len(tops) == 1: c["in"] = [tops[0]]; free.remove(tops[0]); loose.remove(c)
    if len(loose) == 1 and len(free) == 1: loose[0]["in"] = [free[0]]


def _norm_cast(an, n, subjects=None):
    """Makes the analyze answer's cast usable whatever the model returned: a list of {id, name, origin, role, main} with unique ids, shot_list entries with a list of known ids. No characters is a valid answer.
    `subjects` = what the photos show: one list per photo of {at, look} (people or pets). A character is "from the photos" only when it names subject ids in `in` (like "1.2" = subject 2 of photo 1); an id belongs to one character.
    Nobody is made up: photos that show no one, or characters the model did not tie to a subject, give no photo character."""
    subjects = subjects or []; known = {f"{k}.{j}" for k, subs in enumerate(subjects, 1) for j in range(1, len(subs) + 1)}; chars, seen = [], set()
    for c in (an.get("characters") if isinstance(an.get("characters"), list) else []):
        if isinstance(c, str): c = {"id": c, "name": c}
        if not isinstance(c, dict) or not _s(c, "name") and not _s(c, "id"): continue
        cid = re.sub(r"[^a-z0-9_]+", "_", str(c.get("id") or c["name"]).lower()).strip("_") or f"c{len(chars) + 1}"
        if cid in seen: continue
        seen.add(cid); chars.append({"id": cid, "name": str(c.get("name") or c["id"]).strip(), "origin": c.get("origin") if c.get("origin") in ("named", "implied", "invented") else "invented",
                                     "role": str(c.get("role") or "").strip(), "stated_look": ", ".join(re.sub(r"\([^)]*\)", "", x).strip(" .") for x in re.split(r"[,;]", str(c.get("stated_look") or "")) if re.sub(r"\([^)]*\)", "", x).strip(" ."))[:160], "main": bool(c.get("main")), "in": subject_ids(c.get("in"), subjects)[0] if isinstance(c.get("in"), list) else []})
    _auto_link(chars, subjects)
    taken = set()
    for c in chars:
        c["in"] = [x for x in dict.fromkeys(c["in"]) if x not in taken]; taken.update(c["in"])
        if c["in"]: c["origin"] = "photo"
        c["photos"] = sorted({int(x.split(".")[0]) for x in c["in"]})
        c["pointers"] = {k: _pointer(subjects[k - 1], min(int(x.split(".")[1]) for x in c["in"] if x.startswith(f"{k}.")) - 1) for k in c["photos"]}
        first = subjects[c["photos"][0] - 1][min(int(x.split(".")[1]) for x in c["in"] if x.startswith(f"{c['photos'][0]}.")) - 1] if c["photos"] else {}
        c["kind"] = first.get("kind", "person"); c["what"] = first.get("what", "")                                  # a person unless the photo showed an animal or an object
        c["looks"] = {k: subjects[k - 1][min(int(x.split(".")[1]) for x in c["in"] if x.startswith(f"{k}.")) - 1].get("look", "") for k in c["photos"]}            # what each photo shows of this person (their clothes there)
    names = set()
    for c in chars:                                                    # people with photos get distinct names
        if c["origin"] == "photo":
            base = c["name"]; nm, k = base, 2
            while nm.lower() in names: nm = f"{base} {k}"; k += 1
            names.add(nm.lower()); c["name"] = nm
    if chars and not any(c["main"] for c in chars): chars[0]["main"] = True
    for sh in an.get("shot_list", [])[:n]:
        ids = sh.get("characters") if isinstance(sh.get("characters"), list) else []
        sh["characters"] = [re.sub(r"[^a-z0-9_]+", "_", str(i).lower()).strip("_") for i in ids]
        sh["characters"] = [i for i in dict.fromkeys(sh["characters"]) if i in seen] if chars else []
        if chars and not sh["characters"]: sh["characters"] = [c["id"] for c in chars if c["main"]]                    # every shot shows the lead: a shot the model left empty gets them (no model call)
    an["characters"] = chars
    an["stated"] = [" ".join(x.split())[:90] for x in (an.get("stated") if isinstance(an.get("stated"), list) else []) if isinstance(x, str) and x.strip()][:24]        # the concrete details the user's own request states
    an["place"] = " ".join(str(an.get("place") or "").split())[:40] if not isinstance(an.get("place"), (list, dict)) else ""
    an["kind"] = an.get("kind") if an.get("kind") in ("explainer", "story", "mood") else "explainer"
    an["narration_voice"] = an["narration_voice"].strip() if _s(an, "narration_voice") else "a neutral narrator"
    m = an.get("music"); mood = " ".join(str(m.get("mood")).split()) if isinstance(m, dict) and isinstance(m.get("mood"), str) else ""
    lyr = re.sub(r"[ \t]+", " ", m["lyrics"]).strip()[:1200] if mood and isinstance(m.get("lyrics"), str) else ""
    bpm = m.get("bpm") if mood and isinstance(m.get("bpm"), (int, float)) and not isinstance(m.get("bpm"), bool) and 40 <= m.get("bpm") <= 200 else None
    an["music"] = ({"mood": mood, **({"lyrics": lyr} if lyr else {}), **({"bpm": int(bpm)} if bpm else {})}) if mood else None
    an["pace"] = an.get("pace") if an.get("pace") in PACES else ""                 # the style of the background music when the request asked for one, and the words of a sung song
    an["goal"] = " ".join(str(an.get("goal") or "").split())[:80] if an["pace"] == "action" and isinstance(an.get("goal"), str) else ""      # the destination, only for travel toward one
    an["set"] = " ".join(an["set"].split())[:300] if isinstance(an.get("set"), str) else ""                                  # the one unchanging place the whole piece happens in; "" when it moves between places
    an["narrators"] = voices.norm_narrators(an.get("narrators"))                                  # [] unless the request asked for several people to speak the voice-over
    return an


def _compress(cfg, text, room):
    """The composer's last LLM step: the facts that must stay do not fit, so the model writes them shorter (the composer checks the result and ignores a bad answer)."""
    def ok(o): return None if isinstance(o, dict) and isinstance(o.get("prompt"), str) and 0 < len(o["prompt"].rstrip(". ")) <= room else f"the prompt must be at most {room} characters"
    o = llm.ask_json(cfg["llm"], "You shorten a picture description without losing what matters.",
                     f"Rewrite this picture description in at most {room} characters. Keep every person tag in parentheses exactly as written, every item of clothing, the place and the action; drop adjectives first.\nDescription: {json.dumps(text, ensure_ascii=False)}\n"
                     "Return JSON: {\"prompt\": the shorter description}", temperature=0.2, max_tokens=500, check=ok)
    return o["prompt"]


def select_refs(cast, ids, k, max_refs=2):
    """Which photos go with picture number `k`, and which reference image shows whom. Only the people IN this picture count, and as few photos as cover them are sent (more made pictures worse: duplicated people, the photos' backgrounds and bystanders leaking in).
    Greedy cover: take the photo that has the most of the people still uncovered; when several tie, the picture number picks one so that over a video every photo is used. At most `max_refs`; a person left without a photo is described by words only.
    Returns (photo numbers in the order they are sent, {character id: label})."""
    by_id = {c["id"]: c for c in cast}; people = [by_id[i] for i in ids if i in by_id and by_id[i].get("photo") and by_id[i].get("photos")]
    left = {c["id"]: c for c in people}; order, chosen = [], {}
    while left and len(order) < max(1, max_refs):
        cover = {}
        for c in left.values():
            for n in c["photos"]: cover.setdefault(n, []).append(c)
        best = max(len(v) for v in cover.values()); tops = sorted(n for n, v in cover.items() if len(v) == best)
        match = {n: sum(len(compose.words(c.get("appearance", "")) & compose.words((c.get("looks") or {}).get(n, ""))) for c in cover[n]) for n in tops}      # a photo whose clothes match the planned outfit leaks less
        tops = [n for n in tops if match[n] == max(match.values())]; n = tops[(k - 1) % len(tops)]
        order.append(n)
        for c in cover[n]: chosen[c["id"]] = n; left.pop(c["id"], None)
    labels = {i: ref_label(by_id[i]["name"], order.index(n) + 1, by_id[i].get("pointers", {}).get(n, "")) for i, n in chosen.items()}
    return order, labels


def char_cap(cfg, an, style_chars=None):
    """How long one character's outfit/appearance may be: the most characters that share a shot split what is left of the prompt after the policy clause, the people clause, the style's look (STYLE_MIN) and SCENE_MIN."""
    cap = cfg["limits"]["image_prompt_chars"]; clause = cfg["policy"].get("image_text", "")
    room = cap - STYLE_MIN - 2 - (len(clause) + 2 if clause else 0) - SCENE_MIN - (len(REF_CLAUSE) + 1)
    together = max([len(x.get("characters", [])) for x in an.get("shot_list", [])] + [1])
    label = max([len(c.get("name", "")) + len(REF_TAG) if c.get("origin") == "photo" else len(c.get("name", "")) for c in an.get("characters", [])] + [6])
    return max(40, min(CHAR_CAP, room // together - (label + 4)))      # the label ("Harry: ") and the separators come out of each character's share


def _trim_words(text, limit):
    text = " ".join(str(text).split())
    if len(text) <= limit: return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(",;:- ")
    return cut or text[:limit]


def cast_line(cast, ids, room, labels=None):
    """The words that describe the characters present in a shot, copied from the cast sheet so every picture says the same thing: "Name: appearance." for each, shortened evenly if they do not fit in `room`."""
    rows = [((labels or {}).get(c["id"]) or c.get("label") or c["name"], c["appearance"]) for i in ids for c in cast if c["id"] == i]
    if not rows: return ""
    def build(each): return " ".join(f"{n}: {_trim_words(a, each).rstrip('.')}." for n, a in rows)
    each = max(len(a) for _, a in rows)
    while len(build(each)) > room and each > 20: each -= 4
    return build(each)


PHOTO_ASK = ('List every person visible in this photo as JSON: {"subjects": [{"at": "left" or "center" or "right" or "only", "look": "at most 10 words: visible hair, glasses, beard, clothing"}]}. '
             '"at" is their place in the photo ("only" when there is one subject). An empty list when no one is visible. No names, no guesses about who they are, no background. '
             'Describe only what they look like, never a pose or an action, furniture, or where they are.')
PHOTO_ASK_REQUEST = ('The user wants this made from the photo: "{query}".\n'
                     'List who or what this photo shows, for making what the user asks. First every person visible. When there is no person, or the request is about an animal or a thing (for example a car, a dog, a pair of shoes), '
                     'list instead the one to three animals or things the request is about. JSON: {{"subjects": [{{"at": "left" or "center" or "right" or "only", "kind": "person" or "animal" or "object", "what": "its name in at most 3 words", '
                     '"look": "at most 10 words: what it looks like (people: hair, glasses, beard, clothing; animals and things: color, make, shape, markings)"}}]}}. "at" is the place in the photo ("only" when there is one subject). '
                     'An empty list when the photo shows nobody and nothing the request is about, for example an empty room or a landscape. '
                     'The look is only what it looks like, never a pose or an action, furniture, or where it is. No names, no guesses about who they are, no background.')


def _parse_subjects(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    try: items = json.loads(m.group(0)).get("subjects") if m else None
    except ValueError: return None
    if not isinstance(items, list): return None
    out = []
    for x in items:
        if not isinstance(x, dict): continue
        e = {"at": x.get("at") if x.get("at") in ("left", "center", "right", "only") else "", "look": " ".join(str(x.get("look") or "").split())[:90]}
        if x.get("kind") in ("animal", "object"): e["kind"] = x["kind"]; e["what"] = " ".join(str(x.get("what") or x["kind"]).split()[:3])[:24]
        out.append(e)
    return out[:8]


def describe_photos(job, cfg, query=""):
    """What each attached photo shows: a list of {at, look} per photo (people or pets; an empty list when no one is in it). The director matches photos to the people of the story from this. Cached in the job folder.
    When a photo cannot be read the answer is one person, so that it is still used; a photo that shows no one is not used."""
    refs = job.reference_paths(); cache = job.dir / "reference" / "people.json"
    try:
        old = json.loads(cache.read_text())
        if isinstance(old, list) and len(old) == len(refs): return old
    except (OSError, ValueError): pass
    out = []
    for k, path in enumerate(refs, 1):
        ask = PHOTO_ASK_REQUEST.format(query=" ".join(query.split())[:300]) if query.strip() else PHOTO_ASK                 # with a request: one question about who or what the photo is for, with the answer forced to JSON; without: the people-only question, as always
        try: subs = _parse_subjects(llm.ask_about_image(cfg["llm"], path.read_bytes(), ask, max_tokens=250, json_mode=bool(query.strip())))
        except Exception as e: subs = None; job.log(f"  photo {k}: could not be read ({str(e)[:80]})")      # noqa: BLE001
        if subs is None: subs = [{"at": "only", "look": ""}]; job.log(f"  photo {k}: assuming one person")
        if subs == []: job.log(f"  photo {k}: shows nobody and nothing the request is about; not used")          # said in words: a photo that is dropped must not be dropped silently
        out.append(subs)
    cache.write_text(json.dumps(out)); job.log("  photos: " + " | ".join(f"{k}: " + (f"{len(x)} subject(s)" if x else "no one") for k, x in enumerate(out, 1)))
    return out


def photo_brief(req, subjects):
    """What the analyze step is told about the attached photos (it cannot see them): who is in each, with ids, and what to give back. Short on purpose."""
    if not req.get("references"): return ""
    who = req.get("reference_who") or []
    other = any(x.get("kind") for subs in subjects for x in subs)
    lines = "\n".join(f"  Photo {k}" + (f" (the user calls it \"{who[k - 1]}\")" if k - 1 < len(who) and who[k - 1] else "") + ": " + ("; ".join(f"{k}.{j} {x['at'] or '?'}: " + (f"{x['what']}, " if x.get("kind") else "") + x['look'] for j, x in enumerate(subs, 1)) if subs else "no one") for k, subs in enumerate(subjects, 1))
    return (("Attached photos and the people and things in them (id, place, look):\n" if other else "Attached photos and the people in them (id, place, look):\n") + lines + "\n"
            + ("A thing (animal or object) in a photo is a character too and is named by what it is. " if other else "") +
            "The same people usually appear in several photos and wear different clothes in each: do NOT make a new character because the clothes differ; list all of a person's ids on one character. Make a separate character only when the user asks for one. "
            "A character who is in a photo gets \"in\": [the ids of that person, one per photo they appear in]. The same person can be in several photos; an id belongs to one character. "
            "You cannot see the photos: give the outfit and role only, never a face or body. Photos with no one are not used. A character in no photo has no \"in\".\n\n")


def analyze(job, cfg, caps, p, req, res, n, sat):
    lim = cfg["limits"]; subjects = describe_photos(job, cfg, req.get("query", "")) if req.get("references") else []
    if subjects and req.get("video") and video.take_quality(cfg): subjects = strip_pose(subjects, req.get("query", ""))       # a photo gives looks, never a pose (unless the request asks for it)
    known = {f"{k}.{j}" for k, subs in enumerate(subjects, 1) for j in range(1, len(subs) + 1)}; asked = []
    for attempt in range(lim["max_research_queries"] + 1):
        def check(o):
            _as_list(o, "rules", "open_details")
            if o.get("characters") is not None and not isinstance(o.get("characters"), list): return "characters must be a list (empty when nobody recurs)"
            chars_in = [c for c in (o.get("characters") or []) if isinstance(c, dict)]
            if known and not asked and not any(subject_ids(c.get("in"), subjects)[0] for c in chars_in):                        # asked once; after that the answer stands (the code links what it can, and the log says when photos were not used)
                asked.append(1); bad = [t for c in chars_in for t in subject_ids(c.get("in"), subjects)[1]]
                return ("the attached photos show " + ("people and things" if any(x.get("kind") for subs in subjects for x in subs) else "people") + " (" + ", ".join(sorted(known)) + "): add the characters who appear in them, each with \"in\": [their ids exactly as listed, like \"1.2\"]"
                        + (f" (you wrote {', '.join(bad[:4])}, which is not a listed id)" if bad else ""))
            sl = o.get("shot_list", [])
            if len(sl) < n: return f"shot_list has {len(sl)} entries, need {n}"
            if not all(_s(x, "topic") and _s(x, "purpose") for x in sl[:n]): return "every shot_list entry needs topic and purpose"
            if not _s(o, "intent") or not _s(o, "title") or not isinstance(o.get("rules"), list) or not isinstance(o.get("open_details"), list): return "need intent, title, rules (list) and open_details (list)"
            return None
        try:
            o = llm.ask_json(cfg["llm"], "You are the director who plans a set of generated pictures before anything is drawn. First analyze what the request really needs.",
                f"Request: {req['query']}\nTone: {p['tone']}\nContent rules: {sat}\n\nMaterial:\n{_facts(res)}\n\n"
                + photo_brief(req, subjects) +
                f"Return JSON with these fields in this order: \"kind\" (\"explainer\" if the request explains something or shows facts, \"story\" if it tells a story or follows someone through events, \"mood\" for a single scene or atmosphere), "
                "\"intent\" (one sentence: what the viewer should understand or feel; for a story, its premise), \"audience\", "
                "\"characters\" (every person, animal, creature, vehicle or product the pictures follow as a recurring subject of a story, never the parts, concepts or things an explanation merely illustrates: [{\"id\": a short lowercase handle, \"name\": how they are called, \"origin\": \"named\" if the request names them or they are a well-known character, \"implied\" if it only refers to them (for example \"his girlfriend\": you choose who they are), \"invented\" if the story needs them, \"role\": a few words, \"stated_look\": only the words of the request itself about this character's clothes, colors and features, copied from it; never anything from the photo descriptions above (empty when the request says nothing about them), \"main\": true for the lead}]; an empty list when nobody recurs, for example when the request explains a natural process or shows objects or places), "
                "\"stated\" (every concrete detail the request itself states: clothes, objects, places, actions, each a short phrase copied from it), \"place\" (the overall location in at most 4 words, empty when there is none), "
                "\"rules\" (the facts and physical or spatial rules every picture must obey, each one short and checkable, taken from the material or from common knowledge; e.g. which way light travels, what is in front of or behind what" + KEEP_IN_VIEW + "), "
                "\"open_details\" (what a generic request leaves open that a picture needs: colors of key objects, positions, which way figures face, setting, time of day, lighting), "
                f"\"title\" (short title for the set), \"shot_list\" (exactly {n} different shots that together cover the request in a sensible order, each {{\"topic\": short subject, \"purpose\": the one idea this picture must convey, "
                "\"characters\": [the ids of the characters visible in this shot, empty when none]" + (CONTINUES_FIELD if req.get("video") and video.chained(cfg) else "") + "}}. " + (FACES_PLAN if req.get("video") and video.take_quality(cfg) and subjects else "") + "For a story the shot_list is an arc (setup, rising tension, a turn, an ending). When there are characters, EVERY shot shows the lead and the others when the shot needs them; a shot without any of them only when the request itself asks for scenery or an establishing shot; "
                "for an explainer without characters every list is empty)" + (", \"narration_voice\" (who speaks the voice-over. When the request has someone talking to themselves, thinking aloud, addressing the viewer or telling their own story, write \"<character name>, in the first person\" and the lines are that character speaking; for every other request write \"a neutral narrator\"" + (VOICE_IN_CHARACTER if req.get("video") and video.take_quality(cfg) else "") + ")" + NARRATORS_CLAUSE if p.get("narrated") else "") + ((MUSIC_CLAUSE_TQ if video.take_quality(cfg) else MUSIC_CLAUSE) if req.get("video") else "") + (PACE_FIELD + GOAL_FIELD if req.get("video") and video.take_quality(cfg) else "") + (SET_CLAUSE if fixed_set_on(cfg, n) else "") + ".",
                temperature=0.5, max_tokens=4000, check=check)
            an = _norm_cast(o, n, subjects)
            if known and not any(c["origin"] == "photo" for c in an["characters"]): job.log("  photos NOT USED: the director could not tie any character to the people in them")
            return an
        except llm.LLMError as e:
            if not p["needs_web"] or attempt >= lim["max_research_queries"]: raise
            job.log(f"not enough shots ({e}); asking the web for more (extra search {attempt + 1} of {lim['max_research_queries']})")
            r = research.ask(cfg["research"], f"{p['research_questions'][0]} Give {n} different items; the ones already known are in the earlier answers.")
            res.append({"question": "more", "text": r["text"], "secs": round(r["secs"], 1)})


def with_outfit(text, outfit, cc):
    """A character's words cut to the limit, but the clothes the model named always survive: the old cut drops the LAST items, and a model that wrote the clothes last lost them (the picture model then dressed the character differently in every shot).
    Without an outfit, or when it is already in the cut text, this is exactly the old cut."""
    final = compose.cut_items(text, cc)
    if not outfit or compose.words(outfit) <= compose.words(final): return final
    keep = compose.cut_items(outfit, max(20, cc // 2)); ow = compose.words(keep)
    rest = ", ".join(i for i in compose.items_of(text) if not compose.words(i) <= ow)
    return ", ".join(x for x in (compose.cut_items(rest, max(10, cc - len(keep) - 2)) if rest else "", keep) if x)


def decide(cfg, req, p, an, res, log=None):
    style_cap = int(cfg["limits"]["image_prompt_chars"] * (cfg.get("director") or {}).get("style_share", 0.25)); style_words = style_cap // 10
    chars = an.get("characters") or []; cc = char_cap(cfg, an)
    asked = [c for c in chars if c["origin"] != "photo"]                  # a subject with a photo is not written by the model: its look is what the request states plus what its photo shows
    no_outfit_asked = []                                                  # a missing outfit is asked for once; after that the answer stands (the writer is never failed over it)
    def check(o):
        if not isinstance(o.get("decisions"), list) or not o["decisions"]: return "decisions must be a non-empty list"
        if asked:
            cast = o.get("cast")
            if not isinstance(cast, list) or {str(c.get("id")) for c in cast if isinstance(c, dict)} < {c["id"] for c in asked}: return "cast needs one entry for EVERY character id: " + ", ".join(c["id"] for c in asked)
            for c in [c for c in cast if isinstance(c, dict) and str(c.get("id")) in {a["id"] for a in asked}]:                     # the others are not written by the model
                ap = c.get("appearance") if isinstance(c, dict) else None
                if not isinstance(ap, str) or not ap.strip(): return "every cast entry needs an appearance"
                if len(ap) > cc * 1.3: return f"the text of {c.get('id')} is {len(ap)} characters; at most {cc}, keep only what makes them recognizable"
                if not no_outfit_asked and not (isinstance(c.get("outfit"), str) and c["outfit"].strip()):
                    no_outfit_asked.append(1); return f"every cast entry needs an outfit: what {c.get('id')} wears, with the colors (for an animal, vehicle or object: its colors and markings)"
        st = o.get("style")
        if not isinstance(st, dict) or not all(_s(st, k) for k in ("look", "palette", "lighting", "camera")): return "style needs look, palette, lighting and camera"
        return None
    o = llm.ask_json(cfg["llm"], "You are the director fixing every open detail before the pictures are drawn, so nothing is left for the picture model to guess.",
        f"Request: {req['query']}\nTone: {p['tone']}\nKind: {an.get('kind', 'explainer')}\nIntent: {an['intent']}\nRules every picture must obey: {json.dumps(an['rules'], ensure_ascii=False)}\nOpen details: {json.dumps(an['open_details'], ensure_ascii=False)}\n"
        + (f"Characters: {json.dumps([{k: c[k] for k in ('id', 'name', 'origin', 'role', 'main')} for c in chars], ensure_ascii=False)}\n" if chars else "")
        + (f"Characters who speak (their gender is fixed by their voice; write them as that gender): {json.dumps([{'id': x['character'], 'gender': x['gender']} for x in an.get('narrators') or [] if x.get('character')], ensure_ascii=False)}\n" if any(x.get("character") for x in an.get("narrators") or []) else "") + "\n"
        + ((DIRECTION_DECISION + (GOAL_DECISION.format(goal=an["goal"]) if an.get("goal") else "")) if req.get("video") and video.take_quality(cfg) and an.get("pace") == "action" else "") +
        "Return JSON: {\"decisions\": [{\"detail\": ..., \"value\": a concrete choice (exact colors, positions, directions)}] for EVERY open detail, "
        "\"style\": (the four fields together at most " + str(style_words) + " words, no color codes) {\"look\": one phrase for a single consistent look for ALL pictures that fits the request and tone (photographic realism, a rendering technique, an illustration style: whatever fits" + (REALISM_DEFAULT if req.get("video") and video.take_quality(cfg) else "") + "), \"palette\": ..., \"lighting\": ..., \"camera\": ...}, "
        + ("\"cast\": [one entry for each character whose origin is not \"photo\" (the others get their look from their photos): {\"id\": the character's id, \"appearance\": what they look like in EVERY picture, as one fixed phrase of at most " + str(cc) + " characters: age and build, face and hair, clothes with their colors, one distinctive detail (never what they do, hold or where they are: that changes from picture to picture); follow the request closely and add nothing it does not call for; concrete and visual, in the look of the style; for a well-known character use their well-known features; characters who appear together must differ clearly in at least two visible traits such as hair color, clothing color, build or headwear, \"outfit\": the clothes they wear with their colors (for an animal, a vehicle or an object: its colors and markings), which is also part of the appearance}], " if asked else "")
        + (RECURRING_TQ if req.get("video") and video.take_quality(cfg) else "\"recurring\": [fixed appearance of every object that appears in more than one shot; empty if none]") + "}", temperature=0.4, max_tokens=3000, check=check)
    o["style"] = fit_style(cfg, o["style"], style_cap, log)
    by_id = {str(c.get("id")): c for c in (o.get("cast") or []) if isinstance(c, dict)}
    def look_of(c):                                                   # one look per subject, decided once and copied into every picture
        if c["origin"] == "photo":
            photo = (c.get("looks") or {}).get(c["photos"][0], "") if c.get("photos") else ""
            return compose.merge_look(c.get("stated_look", ""), photo) or c["role"] or c["name"]
        m = by_id.get(c["id"]) or {}; text = m.get("appearance") or m.get("outfit") or c["role"] or c["name"]
        return ", ".join(str(x) for x in text) if isinstance(text, list) else text
    def outfit_of(c): o = (by_id.get(c["id"]) or {}).get("outfit"); return o.strip() if isinstance(o, str) else ""
    o["cast"] = [{"id": c["id"], "name": c["name"], "origin": c["origin"], "role": c["role"], "main": c["main"], "photo": c["origin"] == "photo", "photos": c.get("photos", []), "pointers": c.get("pointers", {}), "label": c["name"],
                  "kind": c.get("kind", "person"), "what": c.get("what", ""),
                  "appearance": (with_outfit(look_of(c), outfit_of(c), cc) if c["origin"] != "photo" else compose.cut_items(look_of(c), cc))} for c in chars]
    return o


SLACK = 1.1      # the video stage already speeds speech up (caps max_tempo), so a few characters over the budget are harmless; failing a whole job over them is not


def _shot_check(budget, scene_cap=None, motion=True, narration=True, speakers=None, about=False, prev_speakers=None, prev_lines=None, tq=False, prev_about=None, min_chars=0):
    asked = set()                                                          # the narration's subject and speaker labels are each asked for once per shot; after that the answer stands (the writer is never failed over them)
    def check(o):
        sc = o.get("scene")
        if not isinstance(sc, dict) or not all(_s(sc, k) for k in SCENE):
            miss = [k for k in SCENE if not (isinstance(sc, dict) and _s(sc, k))]
            return "scene needs non-empty " + ", ".join(SCENE) + f"; missing or empty: {', '.join(miss)}"
        if scene_cap and len(image_prompt(sc)) > scene_cap: return f"the scene is too long: the compiled picture description is {len(image_prompt(sc))} characters, the limit is {scene_cap}; rewrite every field as one short phrase"
        if not _s(o, "caption") or len(o["caption"]) > 160: return "caption needed, at most 160 characters"
        if motion and (not _s(o, "motion") or len(o["motion"]) > 300): return "motion needed, at most 300 characters"
        if narration and not _s(o, "narration"): return f"narration needed, at most {budget} characters"
        if narration and min_chars and len(o["narration"]) < min_chars and "short" not in asked:                   # take quality: a line fills its shot (asked once), so the video keeps the requested length
            asked.add("short"); return f"the line is too short for its shot: write {min_chars}-{budget} characters, one fuller sentence (it is {len(o['narration'])})"
        if narration and len(o["narration"]) > int(budget * SLACK) and not (tq and "long" in asked):           # take quality: asked once, then the line is cut at a clause (shots()) instead of failing the job
            asked.add("long"); return f"narration needed, at most {budget} characters (it is {len(o.get('narration') or '')})"
        if narration and speakers and o.get("speaker") not in speakers: return f"speaker needed: one of {', '.join(speakers)}"
        if narration and speakers and prev_speakers and len(prev_speakers) >= 2 and prev_speakers[-1] == prev_speakers[-2] == o.get("speaker") and "run" not in asked:       # the narrators trade lines: no third line in a row for one of them (asked once)
            asked.add("run"); return f"the narrators trade lines: {o['speaker']} already spoke the last two lines, so give this one to another narrator (and write it for them)"
        if narration and about:                                            # the line must name what it is about, so that someone who has seen nothing else can follow it
            ab = compose.words(o["about"]) if isinstance(o.get("about"), str) else set()
            if not ab and "about" not in asked: asked.add("about"); return "about needed: the name of what the narration is about (the country, organization, product, event or thing)"
            same = tq and bool({w for w in ab if len(w) > 3} & {w for w in compose.words(prev_about or "") if len(w) > 3})      # take quality: the subject is named when it changes, not in every line ("Eiffel Tower height" after "Eiffel Tower construction" is the same subject)
            if ab and not same and not (ab & compose.words(o["narration"])) and "subject" not in asked: asked.add("subject"); return f"the narration must name its subject: use the words of \"{o['about']}\" in the line itself"
        if narration and prev_lines and "repeat" not in asked and isinstance(o.get("narration"), str):       # no two lines say the same thing (asked once)
            mine = set(re.findall(r"[a-z0-9]+", o["narration"].lower()))
            for j, old in enumerate(prev_lines, 1):
                theirs = set(re.findall(r"[a-z0-9]+", str(old).lower()))
                if tq: mine2, theirs2 = {w for w in mine if len(w) > 3}, {w for w in theirs if len(w) > 3}            # take quality: content words, and a line that mostly restates one is a repeat
                if tq and len(mine2) >= 3 and len(theirs2) >= 3 and len(mine2 & theirs2) / min(len(mine2), len(theirs2)) >= .6 or (mine and theirs and len(mine & theirs) / len(mine | theirs) >= .75): asked.add("repeat"); return f"this line repeats line {j} (\"{str(old)[:60]}\"): say something new that moves the piece on"
        pre = re.match(r"^\s*([A-Za-z][\w ]{0,24}):\s", o.get("narration") or "") if narration and speakers else None
        if pre and "label" not in asked and any(compose.words(pre.group(1)) and compose.words(pre.group(1)) <= compose.words(sp.replace("_", " ")) for sp in speakers):
            asked.add("label"); return f"the narration is only the words to be spoken: no speaker label like \"{pre.group(1)}:\" (the speaker is a separate field)"
        return None
    return check


WEIGHT = {"subject": .50, "setting": .25, "colors": .25}     # share of the scene's character budget per field


LABELS = 25      # "Setting: ", "Colors: ", three full stops and two spaces added by image_prompt


def _weights(cfg):
    w = (cfg.get("director") or {}).get("scene_weights") or WEIGHT
    return w if set(w) == set(SCENE) else WEIGHT


def field_limits(scene_cap, weights=None):
    """Per-field character limits that add up to the scene budget (LABELS characters go to the labels and punctuation image_prompt adds). They guide the writer; only the total is enforced."""
    return {k: max(15, int((scene_cap - LABELS) * w)) for k, w in (weights or WEIGHT).items()}


DANGLING = re.compile(r"(?:\s+(?:in|on|at|of|to|from|with|and|or|the|a|an|by|for|as|into|onto|while|that|his|her|its|their))+$", re.I)


def _cut_phrase(text, n):
    """guard.cut, then drop the words a phrase cannot end on ("Harry stands motionless in" -> "Harry stands motionless")."""
    t = _cut(text, n); t2 = DANGLING.sub("", t).rstrip(" ,;:-")
    return t2 if len(t2) >= min(15, len(t)) else t


def _trim_longest(d, keys, measure, limit, floor=15, lim=None):
    """Last resort: shorten fields at a word boundary until measure(d) <= limit. Never raises. With `lim` (each field's own character limit) the fields that are over THEIR limit are cut to it first, so one long
    field does not eat the room of the field the picture depends on most; only then is the longest field shortened."""
    d = dict(d)
    if lim:
        for k in keys:
            if measure(d) <= limit: return d
            if len(d[k]) > max(floor, lim.get(k, 0)): d[k] = _cut_phrase(d[k], max(floor, lim[k]))
    for _ in range(40):
        excess = measure(d) - limit
        if excess <= 0: return d
        k = max((k for k in keys if len(d[k]) > floor), key=lambda k: len(d[k]), default=None)
        if k is None: return d
        d[k] = _cut_phrase(d[k], max(floor, len(d[k]) - excess))
    return d


def _changed(a, b, keys): return ", ".join(f"{k} {len(a[k])}->{len(b[k])}" for k in keys if a[k] != b[k])


def fit_scene(cfg, scene, lim, scene_cap, log=None, info=None):
    """Keep the compiled scene within its character budget (long picture prompts reset the 3090 box); the budget is what is left of the whole-prompt cap after the style line and the no-text clause. A scene that fits is
    accepted as written. Otherwise the writer rewrites it (only this shot), up to 3 rounds with more freedom each time, told the exact lengths. If it still does not fit, the longest fields are trimmed at a word
    boundary (logged). A job is never failed for length."""
    def measure(sc): return len(image_prompt(sc).rstrip(". "))
    def check(o): return None if isinstance(o, dict) and all(_s(o, k) for k in SCENE) else "need all the scene fields as non-empty text"
    for rnd, temp in enumerate((0.2, 0.5, 0.8), 1):
        n = measure(scene)
        if n <= scene_cap:
            if info is not None: info["method"] = "none" if rnd == 1 else "rewrite"
            return scene
        over = {k: f"{len(scene[k])} -> at most {lim[k]}" for k in SCENE if len(scene[k]) > lim[k]} or {k: f"{len(scene[k])} -> at most {lim[k]}" for k in SCENE}
        try:
            o = llm.ask_json(cfg["llm"], "You shorten text without losing the key facts.",
                f"These picture-scene fields compile into a description of {n} characters, but it must be at most {scene_cap}. Rewrite ONLY the fields listed below so each is within its limit, and copy the other fields unchanged.\n"
                f"Keep every color, position, direction and the main subject; drop adjectives, repeated words and extra detail; every field must stay a complete phrase.\n"
                f"Fields: {json.dumps(scene, ensure_ascii=False)}\nFields that are too long (current length -> limit in characters): {json.dumps(over)}\n"
                "Return JSON with the same keys.", temperature=temp, max_tokens=1500, check=check)
        except llm.LLMError:
            break
        new = {k: o[k] for k in SCENE}
        if info is not None: info["rewrites"] = rnd
        if log: log(f"  scene rewrite {rnd}: {n} -> {measure(new)} characters (budget {scene_cap})")
        scene = new
    cut = _trim_longest(scene, SCENE, measure, scene_cap, lim=lim)
    if info is not None: info["method"] = "trim" if cut != scene else ("rewrite" if info.get("rewrites") else "none")
    if log and cut != scene: log("  scene trimmed at a word boundary to fit the cap: " + _changed(scene, cut, SCENE))
    return cut


STYLE = ("look", "palette", "lighting", "camera")


def fit_style(cfg, st, style_cap, log=None):
    """The style line is shared by every picture. One rewrite if it is over 115% of its share, then a word-boundary trim of the longest field; never raises."""
    hard = int(style_cap * 1.15)
    def measure(s): return len(style_line(s))
    if measure(st) > hard:
        try:
            o = llm.ask_json(cfg["llm"], "You shorten text without losing the key facts.",
                f"Shorten these four style fields so that together they are at most {style_cap} characters (now {measure(st)}). Keep the overall look; each stays a short phrase, no color codes.\nFields: {json.dumps({k: st[k] for k in STYLE}, ensure_ascii=False)}\nReturn JSON with the same four keys.",
                temperature=0.3, max_tokens=800, check=lambda o: None if isinstance(o, dict) and all(_s(o, k) for k in STYLE) else "need all four fields as non-empty text")
            new = {**st, **{k: o[k] for k in STYLE}}
            if log: log(f"  style rewrite: {measure(st)} -> {measure(new)} characters (limit {hard})")
            st = new
        except llm.LLMError:
            pass
    cut = _trim_longest(st, STYLE, measure, hard)
    if log and cut != st: log("  style trimmed at a word boundary: " + _changed(st, cut, STYLE))
    return cut


SHOT_HEAD = ("The scene's fields are compiled into ONE picture description that must stay under {scene_cap} characters in total, so every field is limited in characters: {field_limits}. Write each as one short phrase (no color codes). Return JSON with these fields in this order: \"rules_applied\" (which of the rules apply to this shot and how the scene obeys them), "
             "\"scene\": {\"subject\": who or what is shown and what it is doing; say where the key things sit and which way people face only when that matters to the idea, \"setting\": where, with the framing or camera angle, \"colors\": the colors of the key objects and the light}, "
             "\"caption\" (one line in the requested tone, under 160 characters, no hashtags)")
SHOT_MOTION = ", \"motion\" (ONE or TWO sentences for an image-to-video model: what moves and how the camera moves, gentle and physically plausible; do not re-describe the picture)"
SHOT_MOTION_NATURAL = (", \"motion\" (ONE or TWO sentences for an image-to-video model: what moves and how the camera moves, physically plausible, at natural real-time speed with the pace named (a normal walk, a brisk walk, a run); "
                       "never the words slowly, gently, softly, subtly, slightly, smoothly or steadily, which make the video look like slow motion; the camera keeps every character in frame (no tilt or pan away from them) and keeps the same distance and height for the whole shot (no zoom, no push-in or pull-back; it may follow the subjects sideways); no acrobatics, spins or jumps; do not re-describe the picture)")      # [director] chain on
CONTINUES_FIELD = (", \"continues\": true when this shot is the same continuous moment as the shot before it: the same characters in the same place and the same action simply going on, seen by the camera at the same distance and angle with everyone staying in frame (a walk that goes on, a talk that goes on); "
                   "false for the first shot and whenever the place, the people, the action, the camera angle or the shot size changes (a close-up, an over-the-shoulder view, a tilt to the sky is a new shot)")         # asked only for a video with [director] chain on
CONTINUES_SHOT = ("This shot continues the previous shot without a cut: the video keeps the previous shot's picture and only moves on, so keep the same place and the same people in the same places, and write in motion how the same action goes on; "
                  "the camera keeps the same distance and angle and keeps everyone in frame (no tilt or pan away from them, no close-up, no new angle); never add new objects or people or a change of place. ")
MUSIC_CLAUSE = (", \"music\" (ONLY when the request asks for background music, a song, a score or a soundtrack: {\"mood\": the style of the music as genre, instruments and tempo in about 15 words (for a sung song add: catchy chorus, warm vocals), "
                "\"lyrics\": only when the request asks for a sung song: original lyrics about the video's subject, at most 900 characters, in [Verse 1], [Chorus], [Verse 2], [Chorus] blocks; the chorus is a hook of four short rhythmic lines that repeats unchanged and ends on the subject's name or the title; otherwise an empty string}; "
                "for every other request null)")
MUSIC_CLAUSE_TQ = (", \"music\" (ONLY when the request asks for background music, a song, a score or a soundtrack: {\"mood\": the style of the music as genre, instruments and tempo in about 15 words: the genre the request names "
                   "always wins; otherwise it follows the pace (action: upbeat pop or dance; presenting: light and steady under the voice; scenic: cinematic or ambient; calm: a gentle ballad); a catchy song is pop with a catchy chorus "
                   "and the lead vocals up front; orchestral, ambient or chimes only when the request asks for them, "
                   "\"bpm\": the tempo as a number that fits that style (a ballad 70-90, pop 110-130, dance 120-128), "
                   "\"lyrics\": only when the request asks for a sung song: original lyrics about the video's subject, at most 900 characters, in [Verse 1], [Chorus], [Verse 2], [Chorus] blocks; the chorus is a hook of four short rhythmic lines that repeats unchanged and ends on the subject's name or the title; otherwise an empty string}; "
                   "for every other request null)")       # [director] take_quality (owner 2026-11-26: "catchy" songs came out slow and instrumental; no tempo was ever sent)


SET_FOCUS = (", \"set\" (does the request put its speakers or subject in ONE unchanging place seen from a camera that does not travel, such as a studio, room, desk, classroom or stage, with nothing saying they go anywhere else? Places that are only talked about or shown on a screen do not count: what counts is where the people and the camera are. "
             "If yes: a description of the empty place itself, its walls, furniture, equipment and light, in at most 40 words and without any person in it. If the piece moves between places, follows travel or shows different locations: an empty string)")
NARRATORS_FOCUS = (", \"narrators\" (who speaks. When a person shown on screen speaks, such as a presenter, host, reporter, teacher or anchor, or the request names speakers by gender or role, list each one. A person shown on screen who is asked to report, explain or present something speaks it aloud, so they are a speaker: "
                   "[{\"id\": a short lowercase handle, \"label\": who they are in a few words, \"gender\": \"male\" or \"female\" (the gender the request states, or when it states none the gender of the person shown), "
                   "\"character\": the id of the character shown who speaks, from the list above, or an empty string when the speaker is not shown}]. When the voice-over is neutral, or a character tells their own story in the first person: an empty list)")
FIXED_PLACE = ("The whole piece happens in one fixed place that is shown in a reference picture and does not change: the setting says the same place in the same words as the earlier shots, and only what this shot needs differs "
               "(what people do, what any screens or boards show, the framing). ")
KEEP_IN_VIEW = ("; and what every picture must keep in view for the intent to land, such as the subjects whose relationship or action the piece is about, so that they are seen together, or the thing being explained")
SET_CLAUSE = (", \"set\" (ONLY when the whole piece takes place in ONE unchanging place seen from a camera that does not travel, for example when the request puts its speakers or subject in one studio, room, desk, classroom or stage and nothing says they go anywhere else: a description of the empty place itself, "
              "its walls, furniture, equipment and light, in at most 40 words and without any person in it; when the piece moves between places, follows travel or shows different locations: an empty string)")
NARRATORS_CLAUSE = (", \"narrators\" (a list with one entry per speaking voice the request asks for, whether it is heard as a voice-over or spoken by someone shown on screen. When the request asks for particular speakers, such as a female narrator, "
                    "a woman news reader, a male anchor, two anchors, or a host and a guest, list every one of them: [{\"id\": a short lowercase handle, \"label\": who they are in a few words, \"gender\": \"male\" or \"female\"}]. "
                    "A character who is only part of the story and is not asked to speak does not count. When the request names no speaker's role or gender, return an empty list)")
SHOT_ABOUT = (", \"about\" (what the narration line is about, as the plain name of the thing it concerns: the country, organization, product, event, place or idea; the narration must use these words)")
SHOT_NARRATION = ", \"narration\" (what the narrator says over this picture; at most {budget} characters; spoken language; no stage directions)"


SHOT_VIEW = (", \"view\" (the camera view of this shot, one of: front (the subjects seen from the front or three-quarter front, head-on or close up), side (seen from the side), rear (seen from behind), "
             "other (aerial, interior, abstract, or nobody facing the camera))")
VIEWS = ("front", "side", "rear", "other")


COLORS_NOT_CLOTHES = ("\"colors\": the colors of the key objects and the light}", "\"colors\": the colors of the place, the key objects and the light, never the characters' clothes (their outfit is fixed by the cast line)}")      # [director] take_quality: a colors field that named clothes overrode the cast outfit (Paris benchmark picture 5)


def shot_format(video=True, narrated=True, speakers=None, emotions=None, views=False, about=False, natural=False):
    """The fields a shot needs: always scene and caption; a motion line only for a video; a narration line only for a narrated video; and, only when several narrators were asked for, who speaks the line and how."""
    who = ((f", \"speaker\" (who says this line, one of: {', '.join(speakers)}; they trade lines like a conversation, reacting to each other, and the same one never speaks three lines in a row)" if speakers else "")
           + (f", \"emotion\" (how this line is delivered, one of: {', '.join(emotions)})" if speakers and emotions else "")) if narrated else ""
    return (SHOT_HEAD.replace(*COLORS_NOT_CLOTHES) if natural else SHOT_HEAD) + ((SHOT_MOTION_NATURAL if natural else SHOT_MOTION) if video else "") + (SHOT_ABOUT if narrated and about else "") + (SHOT_NARRATION if narrated else "") + who + (SHOT_VIEW if views else "") + "."


SHOT_FORMAT = shot_format()


def prompt_budget(cfg, dec):
    """How the whole-prompt cap is spent: style line + no-text clause + scene (same assembly as pipeline.images: scene, style, clause), and the per-field limits of the scene."""
    clause = cfg["policy"].get("image_text", ""); style = len(style_line(dec["style"]))
    scene_cap = cfg["limits"]["image_prompt_chars"] - style - 2 - (len(clause) + 2 if clause else 0)
    if scene_cap < 200: raise llm.LLMError(f"only {scene_cap} characters are left for the scene after the style line and the no-text clause; raise [limits] image_prompt_chars")
    return {"cap": cfg["limits"]["image_prompt_chars"], "style_chars": style, "clause_chars": len(clause), "scene_cap": scene_cap, "limits": field_limits(scene_cap, _weights(cfg))}


def mentioned(cast, ids, text):
    """The cast members the scene text names (their name, or a first name used alone when no other member shares it) who are not in `ids`: a character shown in a picture must be in the shot so that their description and reference picture come with it."""
    out, text = [], str(text or ""); tw = compose.words(text)
    firsts = collections.Counter((re.findall(r"[A-Za-z']+", re.sub(r"^\s*the\s+", "", c["name"], flags=re.I)) or [""])[0].lower() for c in cast)
    for c in cast:
        if c["id"] in ids: continue
        nw = compose.words(c["name"]); toks = re.findall(r"[A-Za-z']+", re.sub(r"^\s*the\s+", "", c["name"], flags=re.I)); first = toks[0] if toks else ""
        if (nw and nw <= tw) or (len(toks) >= 2 and len(first) >= 3 and first[0].isupper() and firsts[first.lower()] == 1 and re.search(rf"\b{re.escape(first)}\b", text)): out.append(c["id"])
    return out


def shots(cfg, caps, req, p, an, dec, res, n, sat, log=None, feed=None, set_no=None, place_nos=None):
    max_refs = int((cfg.get("pipeline") or {}).get("max_refs_per_picture", 2))
    chain_on = bool(req.get("video")) and video.take_quality(cfg)          # the take improvements (natural pace, faces first, no slow-down budget), with or without chaining
    budget = video.narration_budget(caps, [x["gender"] for x in (an.get("narrators") or [])] if req.get("video") and p.get("narrated", True) else [], stitched=chain_on); out = []; bud = prompt_budget(cfg, dec); scene_cap, lim = bud["scene_cap"], bud["limits"]       # the narration budget is sized to the voice that will say the lines
    is_video = bool(req.get("video")); narrated = is_video and p.get("narrated", True)
    narrators = an.get("narrators") or [] if narrated else []; speakers = [x["id"] for x in narrators] if len(narrators) >= 2 else []; emotions = list((cfg.get("emotions") or {}))
    cast = dec.get("cast") or []; views_on = any(c.get("portrait") for c in cast)                # the camera view of each shot is asked for only when portraits are in use
    about_on = narrated and bool((cfg.get("director") or {}).get("narration_subject", True)) and (an.get("kind") == "explainer" or (bool(p.get("needs_web")) and not (is_video and video.take_quality(cfg) and an.get("kind") == "story")))       # a fact-based narrated piece (an explainer, or anything built from researched material, whatever kind the writer calls it): each line must name its subject; a story's narration serves its plot
    fmt = shot_format(is_video, narrated, speakers, emotions, views_on, about_on, natural=chain_on)
    repaired = []
    names = {c["id"]: c["name"] for c in cast}; by_id = {c["id"]: c for c in cast}; story = an.get("kind") == "story"; voice = an.get("narration_voice", "a neutral narrator")
    ctx = (f"Request: {req['query']}\nTone: {p['tone']}\nContent rules: {sat}\nIntent: {an['intent']}\nRules every picture must obey: {json.dumps(an['rules'], ensure_ascii=False)}\n"
           f"Decisions already made: {json.dumps(dec['decisions'], ensure_ascii=False)}\nStyle bible: {json.dumps(dec['style'], ensure_ascii=False)}\nRecurring elements: {json.dumps(dec.get('recurring', []), ensure_ascii=False)}\n"
           + (f"Kind of piece: {an.get('kind', 'explainer')}\nCast (their looks are added to every picture description automatically): {json.dumps([{k: c[k] for k in ('id', 'name', 'role', 'appearance')} for c in cast], ensure_ascii=False)}\n" if cast else "")
           + f"Material:\n{_facts(res)}\n")
    set_all = set_no; pchain = picture_chain(cfg, req) and not set_all
    for k, sh in enumerate(an["shot_list"][:n], 1):
        t_shot = time.time()
        stl = (an.get("storyline") or {}).get("shots") or []; set_no = set_all or ((place_nos or {}).get(stl[k - 1]["place"]) if len(stl) >= k else None)       # take quality: this shot's place picture is its room reference
        chain_k = pchain and k > 1 and len(stl) >= k and stl[k - 1]["place"] == stl[k - 2]["place"] and stl[k - 1].get("size") == stl[k - 2].get("size") and not sh.get("continues"); chained = False      # a new place or a new shot size: drawn on its own (place picture + portraits), so the framing can change      # picture chain: the same place as the shot before
        ids = [i for i in sh.get("characters", []) if i in names]
        for pass_ in (1, 2):                                           # a second pass only when the scene shows a cast member the shot did not list: they come with their description and reference, or the picture model invents them
            order, labels = select_refs(cast, ids, k, max_refs)       # the photos of the people in THIS picture: as few as cover them
            cap_chars = cfg["limits"]["image_prompt_chars"]; clause_len = len(cfg["policy"].get("image_text", "")); clause_ref = ref_clause(cast, ids) if labels else ""
            if chain_k:                                                    # picture chain: the photographed people's photos and the previous picture; no drawn portrait, no place picture
                gated = [dict(c, photo=False) if c.get("portrait") else c for c in cast]; g_order, g_labels = select_refs(gated, ids, k, max_refs)
                chained = len(g_order) < max_refs
                if chained:
                    order, labels = g_order, g_labels; clause_ref = ref_clause(gated, ids) if labels else ""
                    prev_clause = PREV_REF.format(k=len(order) + 1) + (f" The change: {cut_clause(stl[k - 1]['change'], 120).rstrip('. ')}." if stl[k - 1].get("change") else ""); clause_ref = f"{clause_ref} {prev_clause}" if clause_ref else prev_clause
            if not chained: order, clause_ref = with_set(order, clause_ref, set_no, max_refs, "room" if set_all else "place")                  # a fixed set: the room is one more reference
            people = [{"label": labels.get(i) or by_id[i]["name"], "outfit": by_id[i]["appearance"], "fixed": True} for i in ids]       # a subject's words are decided once for the video: every shot says the same
            line = " ".join(f"{pe['label']}: {pe['outfit']}." for pe in people)
            if ids:                                                        # the people's words take what they need first, then the scene; the style (all but its look) gives way before either
                need = len(line) + (len(clause_ref) + 1 if clause_ref else 0)
                scene_cap_k = max(SCENE_MIN, cap_chars - (2 + clause_len if clause_len else 0) - need - min(len(dec["style"].get("look", "")), STYLE_MIN) - 4)
            else: scene_cap_k = scene_cap - (len(clause_ref) + 1 if clause_ref else 0)
            lim_k = field_limits(scene_cap_k, _weights(cfg))
            lim_txt = ", ".join(f"{k2} {v}" for k2, v in lim_k.items())
            start_note, facing = take_start(cast, ids) if chain_on and not sh.get("continues") else ("", [])
            prev = "\n".join(f"  {j}. {x['topic']}" + (f" [{', '.join(names.get(i, i) for i in x['characters'])}]" if x.get("characters") else "") + f": {x['scene']['subject']}" + (f" | narration{' by ' + x['speaker'] if x.get('speaker') else ''}: {x['narration']}" if x.get('narration') else "") for j, x in enumerate(out, 1)) or "  (this is the first shot)"
            who = (f"Characters in this shot: {', '.join(names[i] for i in ids)}. Their looks are added to the picture description automatically, so refer to them by name only and say what each one does, where they stand and which way they face (keep their places consistent with the previous shot); never describe their faces or clothes again. " if ids
                   else ("No character is visible in this shot. " if cast else ""))
            o = llm.ask_json(cfg["llm"], "You are the director writing the full specification of ONE shot of a narrated picture set.",
                f"{ctx}\nShots so far:\n{prev}\n\nNow shot {k} of {n}: topic \"{sh['topic']}\", purpose: {sh['purpose']}\n{who}{(FIXED_PLACE if set_all else PLACE_REF) if set_no else ''}{CONTINUES_SHOT if sh.get('continues') else ''}{start_note}{storyline_note(an.get('storyline'), k) if chain_on else ''}"
                f"" + ((f"The narration is spoken by {voice} and continues the {'story' if story else 'explanation'} from the earlier shots without repeating their openings. " if not narrators else
                    f"The narration is spoken by {narrators[0]['label']} and continues the {'story' if story else 'explanation'} from the earlier shots without repeating their openings. " if len(narrators) == 1 else
                    f"The narration is spoken by {' and '.join(x['label'] + ' (' + x['id'] + ')' for x in narrators)}, taking turns, and continues the {'story' if story else 'explanation'} from the earlier shots without repeating their openings. ") if narrated else "")
                + (f"The goal ({an['goal']}), when it is in view, is ahead of the travellers in their direction, never behind them, always with its fixed form and place. " if chain_on and an.get("pace") == "action" and an.get("goal") else "")
                + (NARRATION_CLEAR + f"The line fills its shot of about {video.clip_seconds(caps):.0f} seconds: {int(budget * FILL)}-{budget} characters. " if narrated and chain_on else "") + (PACE_RULES.get(an.get("pace") or "", "") if chain_on else "")
                + fmt.replace("{budget}", str(budget)).replace("{scene_cap}", str(scene_cap_k)).replace("{field_limits}", lim_txt), temperature=0.5, max_tokens=2500, check=_shot_check(budget, None, is_video, narrated, speakers, about_on, [x.get("speaker") for x in out][-2:], [x.get("narration") for x in out if x.get("narration")] if narrated else None, tq=chain_on, prev_about=(out[-1].get("about") if out else None), min_chars=(int(budget * FILL) if chain_on and narrated else 0)))
            if chain_on and narrated and isinstance(o.get("narration"), str) and len(o["narration"]) > int(budget * SLACK):
                if log: log(f"  shot {k}: line of {len(o['narration'])} characters cut at a clause to {int(budget * SLACK)}")
                o["narration"] = cut_clause(o["narration"], int(budget * SLACK))                     # never fail the job over one long line
            extra = mentioned(cast, ids, o["scene"]["subject"]) if pass_ == 1 else []
            if not extra: break
            ids = ids + extra
            if log: log(f"  shot {k}: the scene also shows {', '.join(names[i] for i in extra)}: written again with them in the shot")
        view = (str(o.get("view") or "").strip().lower() if views_on else ""); view = view if view in VIEWS else ("front" if views_on else "")
        if not chained and view not in ("", "front") and any(by_id[i].get("portrait") for i in ids):       # a reference carries its own camera angle: a rear / side / aerial shot is drawn from the scene and the words, without the portrait (a user's photos stay)
            gated = [dict(c, photo=False) if c.get("portrait") else c for c in cast]
            order, labels = select_refs(gated, ids, k, max_refs); clause_ref = ref_clause(gated, ids) if labels else ""; order, clause_ref = with_set(order, clause_ref, set_no, max_refs, "room" if set_all else "place")
            people = [{"label": labels.get(i) or by_id[i]["name"], "outfit": by_id[i]["appearance"], "fixed": True} for i in ids]; line = " ".join(f"{pe['label']}: {pe['outfit']}." for pe in people)
        raw, info = dict(o["scene"]), {}
        o["scene"] = fit_scene(cfg, o["scene"], lim_k, scene_cap_k, (lambda m, k=k: log(f"  shot {k}: {m.strip()}")) if log else None, info)
        composed = None
        props = fixed_objects(dec.get("recurring"), o["scene"], an.get("goal", "")) if chain_on else []      # take quality: a recurring object or goal the scene shows gets its fixed words, like a character's cast line
        if ids:                                                        # a picture with people: write its final description from prioritised facts (what the user stated first, the director's own details first to go)
            place = an.get("place", ""); setting = compose.items_of(o["scene"]["setting"])
            if place and not compose.words(place) <= compose.words(o["scene"]["setting"]): setting = [place] + setting            # every picture says where it is
            composed = compose.compose(people + props, o["scene"]["subject"], setting, o["scene"]["colors"], [(k2, dec["style"][k2]) for k2 in STYLE if dec["style"].get(k2)], cap_chars, clause_len, clause_ref,
                                       an.get("stated", []), fix=lambda text, room: _compress(cfg, text, room), keep_look=chain_on, min_words=3 if chain_on else 0)
            if log and composed["dropped"]: log(f"  shot {k}: left out to fit the {cap_chars} characters: " + "; ".join(composed["dropped"]))
            if log and composed["fixed"]: log(f"  shot {k}: the people's and the user's words alone were too long and were rewritten shorter")
        if composed and chain_on:                                      # take quality: never send a damaged prompt (cut mid-word, no style, a squeezed character line)
            composed["prompt"], composed["style"], fixes = check_prompt(composed["prompt"], composed.get("style", ""), dec["style"].get("look", ""), people, o["scene"])
            if fixes: repaired.append(k); composed["repaired"] = fixes
            if fixes and log: log(f"  shot {k}: prompt repaired: " + "; ".join(fixes))
        if not composed and props:                                     # no people: the objects' fixed words lead the description, when they fit
            ref_on = bool(clause_ref and (set_no or chained)); pl = " ".join(f"{x['label']}: {x['outfit']}." for x in props); txt = image_prompt(o["scene"], pl) + (" " + clause_ref if ref_on else "")
            if len(txt) <= scene_cap_k + (len(clause_ref) + 1 if ref_on else 0): composed = {"prompt": txt, "dropped": []}
            elif log: log(f"  shot {k}: the fixed object words did not fit and were left out")
        if not composed and clause_ref and (set_no or chained): composed = {"prompt": image_prompt(o["scene"]) + " " + clause_ref, "dropped": []}      # a picture without people still names the room reference
        out.append({"topic": sh["topic"], "purpose": sh["purpose"], **{k2: o[k2] for k2 in ("rules_applied", "scene", "caption", "motion", "narration") + (("about",) if about_on else ()) + (("speaker", "emotion") if len(narrators) >= 2 else ()) if k2 in o},
                    **({"characters": ids, "cast_line": line} if cast else {}), **({"refs": order} if order else {}), **({"expect": {**picture_expect(by_id, ids, o["scene"]["setting"], wears=chain_on), **({"facing": facing} if facing else {}), **(storyline_expect(an["storyline"], k) if chain_on and an.get("storyline") else ({"pose": o["scene"]["subject"]} if chain_on and an.get("pace") == "action" else {})), **({"all": True} if chain_on and an.get("storyline") else {})}} if (order or (chain_on and an.get("storyline"))) and (cfg.get("pipeline") or {}).get("picture_check", True) else {}), **({"view": view} if views_on else {}), **({"prompt": composed["prompt"], **({"style": composed["style"]} if "style" in composed else {}), "dropped": composed["dropped"]} if composed else {}), "fit": info.get("method", "none"), **({"scene_raw": raw} if o["scene"] != raw else {})})
        if chained: out[-1]["prev"] = True                              # picture chain: the pipeline adds the previous shot's final picture as the last reference
        if sh.get("continues"):                                        # no picture of its own: the clip goes on from the take's first picture
            for k2 in ("refs", "expect"): out[-1].pop(k2, None)
            out[-1]["continues"] = True
        out[-1]["secs"] = round(time.time() - t_shot, 1); progress.update(shots_done=k, shots_total=n)
        if feed: feed(("shot", {"topic": out[-1]["topic"], "caption": out[-1]["caption"], "image_prompt": out[-1].get("prompt") or image_prompt(out[-1]["scene"], out[-1].get("cast_line", "")), **({"style": out[-1]["style"]} if "style" in out[-1] else {}), **({"refs": out[-1]["refs"]} if out[-1].get("refs") else {}), **({"expect": out[-1]["expect"]} if out[-1].get("expect") else {}), **({"continues": True} if out[-1].get("continues") else {}), **({"prev": True} if out[-1].get("prev") else {})}))          # the picture can be drawn now
    if chain_on and log: log(f"  prompts repaired: {len(repaired)} of {len(out)}" + (f" (shots {', '.join(map(str, repaired))})" if repaired else ""))
    return out


def check_prompt(prompt, style, look, people, scene):
    """[director] take_quality: the integrity of a composed picture prompt before it is sent. Repairs what it can and says what it did:
    a prompt cut mid-word goes back to its last whole phrase; a missing style gets the look's core back; a character line squeezed to its name alone is reported (the composer refuses such rewrites)."""
    fixes, src = [], compose.words(" ".join([str(v) for v in scene.values()] + [p.get("outfit", "") for p in people] + [p.get("label", "") for p in people] + [style or "", look or ""]))
    last = (re.findall(r"[A-Za-z']+", prompt.rstrip(" .,;:")) or [""])[-1].lower()
    if last and last not in src and not prompt.rstrip().endswith((".", ")", "!", "?")):
        k = max(prompt.rfind(c) for c in ".;,"); prompt = (prompt[:k] if k > len(prompt) * 0.6 else prompt.rsplit(" ", 1)[0]).rstrip(" ,;:") + "."; fixes.append("cut mid-word, back to the last whole phrase")
    core = compose.items_of(look)[0] if compose.items_of(look) else ""
    if core and not (compose.words(core) <= compose.words(f"{prompt} {style}")): style = f"{core}, {style}".strip(" ,") if style else core; fixes.append("style was missing, the look put back")
    for p in people:
        if p.get("prop"): continue
        own = compose.words(p.get("outfit", "")); kept = own & compose.words(prompt)
        if own and len(kept) < min(3, len(own)): fixes.append(f"{p.get('label', '?')}: description squeezed to {len(kept)} of its words")
    return prompt, style, fixes


def image_prompt(scene, cast_line=""):
    """Compile a scene spec into one picture description: the cast sheet's words for the characters present (identical in every shot), then every field the director fixed, in a stable order."""
    scene = {k: LABEL.sub("", HEX.sub("", v)) for k, v in scene.items()}      # the picture model needs plain words: no hex codes, no leaked shot labels
    parts = [scene["subject"].strip().rstrip(".") + ".", f"Setting: {scene['setting'].strip().rstrip('.')}.", f"Colors: {scene['colors'].strip().rstrip('.')}."]
    return " ".join(([cast_line] if cast_line else []) + parts)


def style_line(st): return HEX.sub("", ", ".join(st[k].strip().rstrip(".") for k in ("look", "palette", "lighting", "camera")))


PACES = ("action", "presenting", "scenic", "calm")
RECURRING_TQ = ("\"recurring\": [one entry per object or landmark that appears in more than one shot, and always the goal when the subjects travel toward one (a finish line, a door, a summit): "
                "{\"object\": its short name as the shots will call it, \"appearance\": its look and form in a few words, \"placement\": where it stands in the place, fixed for the whole piece "
                "(for a goal: ahead in the direction of travel, for example strung across the path at its right end)}; empty if none]")      # [director] take_quality, owner 2026-11-26: the finish line changed form and place between shots


DIRECTION_DECISION = ("The subjects travel, so one of the decisions is \"direction of travel\": which way they move across the frame in every shot (left to right, right to left, toward the camera or away from it); "
                      "it stays the same in every shot.\n")      # [director] take_quality, pace action (owner 2026-11-26: runners faced away from the finish)
GOAL_DECISION = ("They travel toward a goal ({goal}): it lies ahead in that direction, and it is written into recurring once with its exact form and placement.\n")
PACE_FIELD = (", \"pace\" (the movement the piece needs, one of: \"action\" (the subjects move or travel: walking, running, dancing, racing, chasing, playing), \"presenting\" (someone talks to the camera "
              "in one place: news, a teacher, a host, a guide explaining), \"scenic\" (places, landscapes, buildings or products, or an explainer without people), \"calm\" (a quiet, emotional or romantic moment, a portrait))")      # [director] take_quality
GOAL_FIELD = (", \"goal\" (only when the request itself has the subjects travel TO something: the finish line of a race, a named place they walk, run or drive to, something they head toward; "
              "its name in a few words. An empty string for a stroll, wandering, dancing, playing or any movement without a destination)")      # [director] take_quality, owner 2026-11-26: a goal is its own intent
PACE_RULES = {                                                       # [director] take_quality: the motion of every shot follows the detected pace (owner 2026-11-26: Leo stood still in 3 of 7 shots and the video felt like slow motion)
    "action": ("Pace of the piece: action. In this shot the subjects visibly move the whole time (walking, trotting, running, playing, dancing, travelling) with a natural gait, never standing still or holding a pose, and the camera tracks them. "
               "Every moving subject faces and moves in the direction of travel fixed in the decisions; one who glances back still moves that way; "
               "people whose faces matter are seen in a three-quarter front view in that direction. "),
    "presenting": "Pace of the piece: presenting. The presenter speaks to the camera with natural gestures, head turns and expressions, staying where they are (seated or standing) unless the request has them walk; a slow camera push or drift is fine. ",
    "scenic": "Pace of the piece: scenic. The camera moves through or around the scene (a pan, push, orbit or fly-over) and anything that naturally moves keeps moving (water, clouds, traffic, people in the distance). ",
    "calm": "Pace of the piece: calm. Small, natural movement (breathing, a glance, a smile, hair in the wind, a slow step) and a gentle camera drift; stillness is fine. "}
POSE = re.compile(r"\b(?:sitting|sits|seated|standing|stands|lying|lies|laying|kneeling|crouching|crouched|squatting|posture|pose|posing|leaning|reclining)\b", re.I)


def strip_pose(subjects, query=""):
    """[director] take_quality: a photo gives looks, never a pose. Each photo subject's look loses the comma-separated items that describe a pose (sitting, standing, posture...), unless the request itself asks for that pose
    (Leo's "sitting posture" from his photo made every picture sit him down, and his clips had to animate a sitting dog into a trot)."""
    asked = {w.lower() for w in POSE.findall(query or "")}
    out = []
    for subs in subjects or []:
        new = []
        for x in subs:
            items = [i for i in compose.items_of(x.get("look", "")) if not POSE.findall(i) or {w.lower() for w in POSE.findall(i)} & asked]       # a pose item stays only when the request asks for that pose
            new.append(dict(x, look=", ".join(items)))
        out.append(new)
    return out


FILL = 0.75      # take quality: a line is at least this share of its budget, so spoken (at 0.92-1.15x) it fills its clip and the video keeps the requested length


NARRATION_CLEAR = ("This shot's line is heard right after the lines above: write ONE complete sentence that makes sense on its own when heard, not a fragment or a headline; "
                   "name the people and things it is about (for example the person's name, the company, the place) instead of he, she, it, they or this, unless the line just before named them; "
                   "let it follow on from the line before, so the whole voice-over tells one connected story or explanation; and say something new: never restate a fact or idea a line above already said. ")      # [director] take_quality, owner 2026-11-26: lines were fragments with unclear he/it/they


REALISM_DEFAULT = ("; photographic realism, real-looking people and places, unless the request itself asks for another look (animated, cartoon, anime, illustration, painting, 3D render, "
                   "pixel art, claymation and the like); a tone such as dark, dramatic or light-hearted is lighting and mood, not a reason to leave realism")      # [director] take_quality, owner 2026-11-26: realistic unless asked otherwise


VOICE_IN_CHARACTER = ("; but write \"<character name>, in the first person\" when a named or described character leads the piece and acts or explains on screen (a detective investigating, an explorer on a quest, a host, "
                      "reporter, guide, historian, teacher or expert presenting or explaining): the lines are then that character speaking in their own manner and voice")      # [director] take_quality: a story led by Sherlock was told as flat fact narration by a neutral narrator


FACES_PLAN = ("Every shot that shows a character from the attached photos shows their faces (front or three-quarter view): no shot from behind or over the shoulder, and no close-up that leaves their faces out "
              "(hands, feet, clothes); vary the shots by distance, place and action instead. ")       # [director] take_quality: the plan, not only the picture, keeps the photographed people recognisable (Paris benchmark: an over-the-shoulder shot drawn from behind)


def one_photo(chars, log=None):
    """[director] take_quality: the cast's photos are cut down to ONE main photo, the one that shows the most photographed characters (on a tie, the first the user gave), for every character it shows; a character not in it keeps
    their own photos. The outfit text and the photo sent with every picture then come from the same photo (several photos in different clothes made the writer mix outfits, "white shirt OR grey hoodie", and each picture copied
    whichever photo the rotation picked: its clothes, posture and backdrop)."""
    pc = [c for c in chars if c.get("photos")]
    if not pc: return None
    count = {}
    for c in pc:
        for n in c["photos"]: count[n] = count.get(n, 0) + 1
    main = min(count, key=lambda n: (-count[n], n))
    for c in pc:
        if main in c["photos"] and len(c["photos"]) > 1:
            c["photos"] = [main]; c["in"] = [x for x in c.get("in", []) if x.startswith(f"{main}.")]
            c["pointers"] = {main: c.get("pointers", {}).get(main, "")}; c["looks"] = {main: (c.get("looks") or {}).get(main, "")}
    if log and len(count) > 1: log(f"  one photo for the cast: photo {main} (shows {count[main]} of {len(pc)} photographed characters)")
    return main


FACE_PART = {"person": "face", "animal": "head and face", "object": "recognisable front side"}      # what shows a subject's identity, by the kind of its photo


def take_start(cast, ids):
    """For the first picture of a take ([director] chain on): every subject from the user's photos must show its identity to the camera, because every chained clip stays anchored to this picture.
    Returns (sentence for the writer, [{"name", "part"}] for the picture check); ("", []) when no photographed subject is in the shot."""
    subs = [c for c in cast if c["id"] in ids and c.get("photo")]
    if not subs: return "", []
    facing = [{"name": c["name"], "part": FACE_PART.get(c.get("kind", "person"), "face")} for c in subs]; parts = " and ".join(dict.fromkeys(f["part"] for f in facing))
    return (f"The video's clip starts from this picture and keeps to it: show {' and '.join(c['name'] for c in subs)} with their {parts} toward the camera (front or three-quarter view), never from behind; "
            "walking away or turning can come later in the motion. "), facing


OBJECT_CHARS = 60      # an object's fixed words are short and are the first thing dropped when a picture's words do not fit (they must never push out the style or a character)


STORYLINE_ASK = ("Write the STORYLINE of the whole piece before any shot is written: the script every shot will follow, so the pictures are one coherent story from start to end.\n"
                 "Return JSON {{\"camera\": the ONE camera angle used in every shot (for example eye level from the side, slightly ahead of the subjects), unless the request itself asks for different angles, \"places\": [{{\"id\": a short handle, \"name\": its name, \"layout\": where the fixed things stand in it, in one sentence (paths, buildings, furniture, the goal), the same every time it is shown}}], "
                 "\"shots\": [exactly {n} entries in order, {{\"place\": a place id, \"what\": what happens in this shot, one sentence, \"state\": how things stand in this shot: who is in frame and where each one is, "
                 "which way they face and in what condition, and where the fixed things are, \"characters\": [the ids of the characters in frame], \"change\": what changes from the shot before (at most two of: a neighbouring place, the camera, the next step of the action), "
                 "\"size\": the shot size, one of wide, medium, close, \"camera\": \"same\" (the one camera angle above; it may track the subjects), or another angle only when the request itself asks for it, \"background\": what is visible behind the subjects in this framing, from the place layout (the landmarks, the goal, the other characters there), \"world\": {{every cast id and every recurring object: {{\"at\": the place id where it is during this shot, in frame or not, \"condition\": its condition in a few words (awake, asleep, running, intact, broken)}}}}, \"moves\": [the ids of the characters or objects that go to another place in this shot]}}]}}.\n"
                 "Rules: follow the shot list's order and ideas; every event happens exactly once, in its own shot, never earlier or later; every shot shows the lead (and the people from the attached photos), "
                 "the other characters only when the shot needs them; a shot without any character only when the request itself asks for scenery; "
                 "carry everything that does not change over to the next shot unchanged (positions, clothes, props, light, time); keep the direction of travel and the place layouts fixed; "
                 "keep the one camera angle in every shot unless the request asks for different angles (a new angle is a new chance to distort people); if the request fixes the camera, every shot uses that camera; the shot size changes by at most one step between neighbouring shots (wide, medium, close: never wide straight to close or back) and stays the same for several shots in a row while the same action goes on in the same place (change it when the story moves to a new moment, not every shot); "
                 "a closer shot still shows behind the subjects what the layout puts there; "
                 "the world is one state that each shot changes by its own event only: every character and object keeps its place and condition from the shot before (asleep, waiting, fallen behind, intact) until a shot changes it, "
                 "and a shot takes place where its characters are: nobody acts, wakes or arrives in a place they are not.\n")      # [director] take_quality, owner 2026-11-26: the director keeps the story coherent


def storyline(cfg, req, p, an, dec, n, log=None):
    """[director] take_quality: the whole piece as one script, written once (places with fixed layouts; per shot: what happens, the state in frame, the characters, the change, the camera). Every shot is then written from
    its own entry and the one before. The document can be long (it is for the writer, never sent to the 3090). None when it cannot be written: the shots are then written as before."""
    ids = {c["id"] for c in dec.get("cast") or []}; asked = set()
    def check(o):
        if not isinstance(o, dict) or not isinstance(o.get("shots"), list) or len(o["shots"]) < n: return f"shots needs exactly {n} entries"
        if not all(isinstance(x, dict) and _s(x, "what") and _s(x, "state") for x in o["shots"][:n]): return "every shot needs what and state"
        sizes = [SIZES.get(str(x.get("size") or "").strip().lower()) for x in o["shots"][:n]]
        jumps = [k + 2 for k in range(n - 1) if sizes[k] is not None and sizes[k + 1] is not None and abs(sizes[k + 1] - sizes[k]) > 1]
        if jumps and "size" not in asked: asked.add("size"); return f"shots {', '.join(map(str, jumps))} jump two shot sizes from the shot before (wide to close or back): change the sizes so that neighbouring shots differ by at most one step"
        bad = world_errors(o["shots"][:n], ids)
        if bad and "world" not in asked: asked.add("world"); return "the world state does not hold together: " + "; ".join(bad[:6]) + ". Fix the places, the shots or the moves so that everything stays where it was until a shot moves it, and each shot takes place where its characters are"
        return None
    try:
        o = llm.ask_json(cfg["llm"], "You are the film director writing the storyline and continuity of a short video before it is shot.",
            f"Request: {req['query']}\nKind: {an.get('kind')}; pace: {an.get('pace') or '-'}; goal: {an.get('goal') or 'none'}\nIntent: {an['intent']}\nRules: {json.dumps(an['rules'], ensure_ascii=False)}\n"
            f"Decisions: {json.dumps(dec['decisions'], ensure_ascii=False)}\nLook: {dec['style'].get('look', '')}\nRecurring objects: {json.dumps(dec.get('recurring', []), ensure_ascii=False)}\n"
            f"Cast: {json.dumps([{k: c[k] for k in ('id', 'name', 'appearance')} for c in dec.get('cast') or []], ensure_ascii=False)}\n"
            f"Shot list: {json.dumps([{'topic': x['topic'], 'purpose': x['purpose']} for x in an['shot_list'][:n]], ensure_ascii=False)}\n\n" + STORYLINE_ASK.format(n=n),
            temperature=0.4, max_tokens=6000, check=check)
    except Exception as e:                                                       # noqa: BLE001  any failure: the shots are written as before, the job goes on
        if log: log(f"  storyline could not be written ({str(e)[:100]}): shots are written one by one as before")
        return None
    places = {str(x.get("id")): {"name": " ".join(str(x.get("name") or "").split())[:60], "layout": " ".join(str(x.get("layout") or "").split())[:300]} for x in o.get("places") or [] if isinstance(x, dict) and x.get("id")}
    shots = []
    for x in o["shots"][:n]:
        shots.append({"place": str(x.get("place") or ""), **{f: " ".join(str(x.get(f) or "").split())[:400] for f in ("what", "state", "change", "camera", "background")}, "size": str(x.get("size") or "").strip().lower()[:10],
                      "characters": [i for i in (x.get("characters") if isinstance(x.get("characters"), list) else []) if i in ids],
                      **({"world": {str(i)[:40]: {"at": str(v.get("at") or "")[:40], "condition": " ".join(str(v.get("condition") or "").split())[:60]} for i, v in list(x["world"].items())[:8] if isinstance(v, dict)}} if isinstance(x.get("world"), dict) else {})})
    cam = " ".join(str(o.get("camera") or "").split())[:160]
    for x in shots:
        if cam and (not x["camera"] or x["camera"].lower().startswith("same")): x["camera"] = cam            # one camera angle for the piece
    if log: log(f"  storyline written: {len(places)} place(s), {len(shots)} shots" + (f", camera: {cam}" if cam else ""))
    return {"places": places, "shots": shots, "camera": cam}


SIZES = {"wide": 0, "medium": 1, "close": 2}


def world_errors(shots, ids):
    """[director] take_quality: the storyline's world state, shot by shot: a character in frame is at the shot's place, and a character or object changes place only in a shot that moves it. Shots without "world" are not judged."""
    bad, last = [], {}
    for k, x in enumerate(shots, 1):
        w = x.get("world") if isinstance(x.get("world"), dict) else None
        if not w: continue
        at = {str(c): str(v.get("at")) for c, v in w.items() if isinstance(v, dict) and v.get("at")}; moves = {str(m) for m in (x.get("moves") if isinstance(x.get("moves"), list) else [])}
        for c in (x.get("characters") if isinstance(x.get("characters"), list) else []):
            if c in ids and at.get(c) and at[c] != x.get("place"): bad.append(f"shot {k}: {c} is in frame but is at {at[c]}, not at {x.get('place')}")
        for c, pl in at.items():
            if c in last and last[c] != pl and c not in moves: bad.append(f"shot {k}: {c} is at {pl} but was at {last[c]} and nothing moved it")
            last[c] = pl
    return bad
PLACE_REF = ("This shot's place is shown in a reference picture (drawn once, empty): keep its layout and landmarks; the setting names the same place in the same words, and only the camera and the subjects change. ")


def storyline_expect(st, k):
    """[director] take_quality: what the supervisor checks a picture against: its storyline place, the state in frame, what must be behind the subjects and the shot size."""
    x = st["shots"][k - 1]; pl = st["places"].get(x["place"], {})
    return {"place": pl.get("name") or x["place"], "pose": f"{x['state']}" + (f" Behind them: {x['background']}." if x.get("background") else "") + (f" Shot size: {x['size']}." if x.get("size") else ""), "all": True}


def place_masters(cfg, an, dec, taken, n):
    """[director] take_quality: one empty picture per storyline place used by two or more shots, drawn first and sent with every shot in that place as its place reference (the fixed-set mechanism, one per place).
    Returns ([reference entries], {place id: number}); nothing when there is a single fixed set, no storyline or no reference backend."""
    st = an.get("storyline")
    if not st or an.get("set") or not fixed_set_on(cfg, n): return [], {}
    uses = collections.Counter(x["place"] for x in st["shots"]); look = portrait_look(dec["style"].get("look", "")); out, nos = [], {}
    for pid, cnt in uses.items():
        pl = st["places"].get(pid)
        if cnt < 2 or not pl or not pl.get("layout"): continue
        num = taken + len(out) + 1; nos[pid] = num
        out.append({"number": num, "id": f"place_{pid}", "name": pl.get("name") or pid, "set": True,
                    "prompt": f"{pl.get('name') or pid}, the complete scene: {pl['layout'].rstrip('. ')}. The whole place fills the frame, with its ground, its surroundings and its sky or walls; never a plain or white background, never an object alone. "
                              f"No people and no animals. Wide view, soft even light, sharp focus" + (f", {look}" if look else ""), "check": pl.get("name") or pid, "empty": True})
    return out, nos


def storyline_note(st, k):
    """[director] take_quality: what shot k (1-based) is written from: the shot before, this shot, the place layout, and the next shot's event (not to be shown yet)."""
    if not st: return ""
    def one(x): pl = st["places"].get(x["place"], {}); return (f"{x['what']} State: {x['state']} Place: {pl.get('name', x['place'])} ({pl.get('layout', '')}). Shot size: {x.get('size') or '-'}; camera: {x['camera']}."
                                                                 + (f" Behind the subjects: {x['background']}." if x.get("background") else "")
                                                                 + (" The world now: " + "; ".join(f"{c} at {(st['places'].get(v['at']) or {}).get('name', v['at'])}" + (f", {v['condition']}" if v.get("condition") else "") for c, v in x["world"].items()) + "." if x.get("world") else ""))
    cur = st["shots"][k - 1]; prev = st["shots"][k - 2] if k > 1 else None; nxt = st["shots"][k] if k < len(st["shots"]) else None
    return ("STORYLINE. " + (f"The shot before: {one(prev)} " if prev else "") + f"THIS SHOT: {one(cur)} " + (f"Change from the shot before: {cur['change']}. " if prev and cur.get("change") else "")
            + (f"The next shot will show: {nxt['what']} Do not show that yet. " if nxt else "")
            + "Write this shot exactly as the storyline says: the same people in frame, positions, states, place layout and camera; add no event, person or object from other shots. ")


def fixed_objects(recurring, scene, goal=""):
    """[director] take_quality: the recurring objects (with a placement) that this scene names, as cast-like entries {label, outfit, fixed} whose words are identical in every picture that shows them."""
    text = compose.words(" ".join(str(scene.get(f, "")) for f in ("subject", "setting")))
    out = []
    for r in recurring if isinstance(recurring, list) else []:
        if not isinstance(r, dict) or not isinstance(r.get("object"), str) or not r["object"].strip(): continue
        name = {w for w in compose.words(r["object"]) if len(w) > 2}
        if not name or not name <= text: continue
        words = ", ".join(x.strip(" .") for x in (str(r.get("appearance") or ""), str(r.get("placement") or "")) if x.strip(" ."))
        if words: out.append({"label": r["object"].strip()[:40], "outfit": _cut(words, OBJECT_CHARS), "prop": True, "goal": bool(goal and compose.words(goal) & name)})
    out.sort(key=lambda x: not x["goal"])
    return out[:2]


def continuity(shot_list, st, log=None):
    """[director] chain with a storyline: a shot continues the one before (one take, its clip goes on from where the last one ended, no restart from a new picture) when the storyline keeps the same place, shot size and characters.
    Measured 2026-11-26: every cut of a 13-picture stroll jumped back to where the previous clip had started (cut 45 vs 5 per frame inside a clip)."""
    for k, sh in enumerate(shot_list):
        a, b = (st[k - 1] if 0 < k <= len(st) else None), (st[k] if k < len(st) else None)
        sh["continues"] = bool(a and b and a["place"] == b["place"] and a.get("size") == b.get("size") and sorted(a.get("characters") or []) == sorted(b.get("characters") or []))
    mark_continues(shot_list, True, log)


def mark_continues(shot_list, on, log=None):
    """The writer's "continues" flags made safe: only with chaining on, never on the first shot, only when the shot shows exactly the characters of the shot before it, and at most video.MAX_TAKE shots per take."""
    run = 1
    for k, sh in enumerate(shot_list):
        want = sh.get("continues") is True
        ok = on and want and k > 0 and sorted(sh.get("characters") or []) == sorted(shot_list[k - 1].get("characters") or []) and run < video.MAX_TAKE
        if want and on and not ok and log: log(f"  shot {k + 1}: not chained to the shot before (" + ("first shot" if k == 0 else "take is full" if run >= video.MAX_TAKE else "different characters") + ")")
        if ok: sh["continues"] = True; run += 1
        else: sh.pop("continues", None); run = 1
    if on and log: log(f"  continuing shots: {sum(1 for x in shot_list if x.get('continues'))} of {len(shot_list)}")


def direct(job, cfg, caps, feed=None):
    try: return _direct(job, cfg, caps, feed)
    except Exception as e:                                                        # noqa: BLE001
        if feed: feed(("error", str(e)))                                         # never leave the picture stage waiting for shots that will not come
        raise


def _direct(job, cfg, caps, feed):
    from . import pipeline
    p, req = job.read("plan.json"), job.state["request"]; res = job.read("research.json"); n = p["count"]; sat = pipeline.policy_text(cfg)
    an = analyze(job, cfg, caps, p, req, res, n, sat)
    mark_continues(an["shot_list"][:n], bool(req.get("video")) and video.chained(cfg), job.log)
    if req.get("video") and video.take_quality(cfg): one_photo(an["characters"], job.log)
    focus_check(job, cfg, p, req, an, n)
    want = None
    if req.get("video"):                                                                       # background music: the request's own words (--music) win over the writer's reading; videos only
        rm = req.get("music"); want = {"mood": " ".join(str(rm.get("mood")).split()), **({"lyrics": an["music"]["lyrics"]} if (an.get("music") or {}).get("lyrics") else {})} if isinstance(rm, dict) and rm.get("mood") else an.get("music")
        if want:
            if not (cfg.get("music") or {}).get("generate", True): music.require(cfg)              # the library is only needed when songs are not generated (it stays the fallback when the song service fails)
            job.log(f"  music wanted: {want['mood']}" + (" (sung)" if want.get("lyrics") else ""))
    if not (req.get("video") and p.get("narrated", True)): an["narrators"] = []              # several narrators only mean something for a narrated video
    if an["narrators"]: voices.require_refs(cfg, an["narrators"]); job.log("  narrators: " + ", ".join(f"{x['label']} ({x['gender']})" for x in an["narrators"]))
    job.log(f"  analyzed: {an['kind']}, {len(an['rules'])} rules, {len(an['open_details'])} open details, " + (f"cast: {', '.join(c['name'] + ' (' + c['origin'] + ')' for c in an['characters'])}" if an["characters"] else "no characters"))
    dec = decide(cfg, req, p, an, res, job.log); job.log(f"  decided {len(dec['decisions'])} details; style: {dec['style']['look'][:70]}")
    for c in dec["cast"]: job.log(f"  cast {c['name']}: {c['appearance']}")
    an["storyline"] = storyline(cfg, req, p, an, dec, n, job.log) if req.get("video") and video.take_quality(cfg) else None
    if an["storyline"]: (job.dir / "director").mkdir(exist_ok=True); job.write("director/00_storyline.json", an["storyline"])        # available at once (a watcher can show it before the pictures)
    if an["storyline"]:
        for sh, x in zip(an["shot_list"][:n], an["storyline"]["shots"]):
            if dec.get("cast") and x["characters"]: sh["characters"] = x["characters"]                 # in frame: who the storyline puts there; a shot it left empty keeps the shot list's (the lead), as the old rule says
        if req.get("video") and video.chained(cfg): continuity(an["shot_list"][:n], an["storyline"]["shots"], job.log)
    portraits = portrait_subjects(cfg, req, an, dec, n)
    room = set_master(cfg, an, dec, len(req.get("references") or []) + len(portraits), n)
    if room: portraits.append(room); job.log("  fixed set (drawn first, the room for every picture): " + an["set"][:90])
    places, place_nos = place_masters(cfg, an, dec, len(req.get("references") or []) + len(portraits), n) if req.get("video") and video.take_quality(cfg) else ([], {})
    if places: portraits.extend(places); job.log("  place pictures (drawn first, the place reference for its shots): " + ", ".join(f"{x['name']} (reference image {x['number']})" for x in places))
    if portraits:
        job.log("  portraits to draw first (the reference for every picture that shows them): " + ", ".join(f"{x['name']} (reference image {x['number']})" for x in portraits))
        if feed: feed(("portraits", portraits))
    photo_subjects = describe_photos(job, cfg, req.get("query", "")) if req.get("references") else []
    if photo_subjects and req.get("video") and video.take_quality(cfg): photo_subjects = strip_pose(photo_subjects, req.get("query", ""))      # the clean reference is drawn from the looks too
    cleans = clean_references(cfg, req, an, photo_subjects)
    if cleans:
        job.log("  clean reference(s) to draw first (the photo of an animal or thing, alone on a plain background, replaces the photo as the reference): photo " + ", ".join(str(c["number"]) for c in cleans))
        if feed: feed(("cleans", cleans))
    if feed: feed(("style", style_line(dec["style"])))
    sh = shots(cfg, caps, req, p, an, dec, res, n, sat, job.log, feed, room["number"] if room else None, place_nos); job.log(f"  wrote {len(sh)} shot specs (shot calls averaged {sum(x['secs'] for x in sh) / max(1, len(sh)):.1f}s)")
    (job.dir / "director").mkdir(exist_ok=True)                       # every step's output, for debugging: what each call produced, before the next step touched it
    job.write("director/01_analyze.json", an); job.write("director/02_decide.json", dec); job.write("director/03_budget.json", prompt_budget(cfg, dec)); job.write("director/04_shots.json", sh)
    job.write("research.json", res)
    job.write("direction.json", {"title": an["title"], "intent": an["intent"], "audience": an.get("audience"), "rules": an["rules"], "open_details": an["open_details"], "decisions": dec["decisions"],
                                 "style": dec["style"], "style_line": style_line(dec["style"]), "recurring": dec.get("recurring", []), "kind": an["kind"], "narration_voice": an["narration_voice"], **({"pace": an["pace"]} if an.get("pace") else {}), **({"storyline": an["storyline"]} if an.get("storyline") else {}), "cast": dec["cast"], "shots": sh, **({"narrators": an["narrators"]} if an["narrators"] else {}), **({"music": want} if want else {})})
    job.write("items.json", {**({"portraits": portraits} if portraits else {}), **({"cleans": cleans} if cleans else {}), "title": an["title"], "cast": [{k: c[k] for k in ("id", "name", "origin", "role", "appearance") + (("photo", "photos") if c.get("photo") else ())} for c in dec["cast"]],
                             "items": [{"topic": x["topic"], "caption": x["caption"], "image_prompt": x.get("prompt") or image_prompt(x["scene"], x.get("cast_line", "")), **({"style": x["style"]} if "style" in x else {}), **({"characters": x["characters"]} if x.get("characters") is not None and dec["cast"] else {}), **({"refs": x["refs"]} if x.get("refs") else {}), **({"expect": x["expect"]} if x.get("expect") else {}), **({"continues": True} if x.get("continues") else {}), **({"prev": True} if x.get("prev") else {})} for x in sh]})
    if feed: feed(("end",))
