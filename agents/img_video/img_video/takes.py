"""Takes: a seamless video from a prompt (and any attached photos). One picture per take, then clips of about 5 s chained from the last frame of the previous clip, so a take has no cut at all; a cut only where the plan starts a new take.
Optional narration (one line per clip, any number of voices) and background music from the local library. Separate from the director path (pipeline.py), which it does not touch."""
import json
import math
import random
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import comfy, config, director, guard, llm, music, progress, verify, video, voices, wan, wan_svi
from .jobs import Job, fingerprint

MAX_SEGMENTS = 12          # clips per video (about a minute)
MAX_TAKES = 3
CONTINUE = "The same movement continues at the same natural pace."

PLAN_ASK = ("You plan a short video from a request. The video is made of takes: one take is ONE continuous shot in one place (no cuts); use a single take unless the request needs a change of place. "
            "A take is drawn as one picture and then continued clip by clip, each clip about 5 seconds.\n"
            "Return JSON: {{\"takes\": [{{\"picture\": the first frame as one picture description of at most 400 characters, keeping the request's own words about subject, place and light{refs}, \"segments\": number of 5-second clips of this take}}], "
            "\"motions\": [one entry per clip of the whole video, in order: what moves and what the camera does during these 5 seconds, one or two sentences of at most 250 characters, continuing from the previous clip of the same take], "
            "\"narrated\": true whenever anyone in the video speaks or a voice is expected (a presenter, anchor, host or reporter reads or explains something, banter or conversation, commentary, narration), false for a video with no spoken part, "
            "\"narrators\": [when narrated and the request names the speakers or their gender: {{\"id\": a short lowercase handle, \"label\": who they are in a few words, \"gender\": \"male\" or \"female\"}}; otherwise an empty list], "
            "\"lines\": [when narrated, one entry per clip: {{\"speaker\": a narrator id or an empty string, \"emotion\": a word such as calm, excited or dry, \"text\": the words spoken during that clip, at most {budget} characters, plain facts or story, no stage directions}}; otherwise an empty list], "
            "\"music\": the style of the background music as genre, instruments and tempo in about 15 words (for a sung song add: catchy chorus, warm vocals), or null when the request wants none, "
            "\"lyrics\": only when the request asks for a sung song: original lyrics about the video's subject, at most 900 characters, in [Verse 1], [Chorus], [Verse 2], [Chorus] blocks; the chorus is a hook of four short rhythmic lines that repeats unchanged and ends on the subject's name or the title; otherwise an empty string}}.\n"
            "Rules for every take: (1) every clip of a take continues the SAME action: one continuing movement, and for subjects that travel the same way of moving in every clip with a tracking camera at the same distance; "
            "never put different events, new objects or changes of place into the clips of one take (a different event or place is a new take). "
            "(2) The first picture shows everyone and everything that moves at full body, wide enough that the movement has room, already in the pose of the action (mid-stride if they travel), unless the request asks for a close-up; "
            "but when a reference photo is attached, frame that subject large enough to keep its identity, which overrides the full-body default: a medium shot of a person or animal from the chest or waist up with the face or head large in the frame, an object filling about half the frame width. "
            "(3) No acrobatics, spins, jumps, handstands, close-ups, cuts or changes of shot size inside a take. "
            "(3b) Describe every motion at natural, real-time speed and name the pace (a normal walk, a brisk walk, a run); never use the words slowly, gently, softly, subtly, slightly, smoothly or steadily, which make the video look like slow motion. "
            "(4) Describe the place by its most recognisable specific features (landmarks, typical architecture, signs, typical objects); for a named city, building or world, keep one landmark of it in view in the distance, so that the place can be recognised. "
            "(5) For a named person or character (from a story, a film or history), write into the picture the features that make them recognisable: face accessories, hair, signature clothing, marks.\n"
            "The video is {seconds} seconds long, so {clips} clips.\n")


def clip_seconds(caps): return video.clip_seconds(caps)


def max_seconds(caps):
    """The longest video the takes path makes: MAX_SEGMENTS clips, the first whole and every later one shortened by the SVI overlap."""
    v = caps["video"]; return (v["frames"] + (MAX_SEGMENTS - 1) * (v["frames"] - wan_svi.overlap_frames(1))) / v["wan_fps"]


def length_note(seconds, caps):
    m = max_seconds(caps); return f"the longest video this path makes is about {m:.0f} s; {float(seconds):g} s was asked for" if float(seconds) > m + 1 else ""


def resolve_seconds(plan, arg):
    """The length: what the director planner read from the request text (or was passed), else the caller's, else 30."""
    s = plan.get("seconds") if isinstance(plan, dict) else None
    if isinstance(s, (int, float)) and not isinstance(s, bool) and s > 0: return s
    return arg if isinstance(arg, (int, float)) and not isinstance(arg, bool) and arg > 0 else 30


def budget(caps, genders):
    """Characters a narration line may have: the clip's length (the voice may be sped up slightly, never cut) minus the lead-in and tail, at the slowest narrator's measured speaking rate."""
    v, p = caps["video"], caps["padding"]; rate = config.cap(caps, "tts_chars_per_second")
    known = [config.cap(caps, "tts_chars_per_second_voices", g) for g in (genders or []) if g in (caps.get("tts_chars_per_second_voices") or {})]
    if known: rate = min(known)
    return int((clip_seconds(caps) * v["max_tempo"] - p["lead_seconds"] - p["tail_seconds"]) * rate)


def _cut(text, n):
    """A line over the budget is cut at the last clause end (; , . :) that keeps most of it, else at the last word."""
    t = " ".join(str(text).split())
    if len(t) <= n: return t
    head = t[:n]; k = max(head.rfind(c) for c in ";,.:")
    if k >= int(n * 0.3): return head[:k].rstrip(" ,;:")
    return (head.rsplit(" ", 1)[0] or head).rstrip(" ,;:")


def normalize(raw, seconds, caps, has_refs, fallback=None):
    """The planner's answer made usable whatever it returned: whole clips for the length, one to three takes with at least one clip each, a motion for every clip, narration lines cut to the budget."""
    raw = raw if isinstance(raw, dict) else {}; total = max(1, min(MAX_SEGMENTS, math.ceil(float(seconds) / clip_seconds(caps) - 0.02)))
    ts = [{"picture": " ".join(t["picture"].split()), "segments": max(1, int(t["segments"])) if isinstance(t.get("segments"), (int, float)) and not isinstance(t.get("segments"), bool) else 1}
          for t in (raw.get("takes") if isinstance(raw.get("takes"), list) else []) if isinstance(t, dict) and isinstance(t.get("picture"), str) and t["picture"].strip()]
    ts = ts[:min(MAX_TAKES, total)] or [{"picture": " ".join(str(fallback or "a scene").split()), "segments": total}]
    i = 0
    while sum(t["segments"] for t in ts) < total: ts[i % len(ts)]["segments"] += 1; i += 1
    i = len(ts) - 1
    while sum(t["segments"] for t in ts) > total:
        if ts[i % len(ts)]["segments"] > 1: ts[i % len(ts)]["segments"] -= 1
        i -= 1
    ms = [" ".join(m.split()) for m in (raw.get("motions") if isinstance(raw.get("motions"), list) else []) if isinstance(m, str) and m.strip()][:total]
    ms += [CONTINUE] * (total - len(ms))
    nars = voices.norm_narrators(raw.get("narrators")) if raw.get("narrated") else []
    narrated = bool(raw.get("narrated")); out = {"takes": ts, "motions": ms, "narrated": narrated, "narrators": nars, "lines": [], "music": raw.get("music").strip() if isinstance(raw.get("music"), str) and raw["music"].strip() else None,
           "lyrics": (re.sub(r"[ \t]+", " ", raw["lyrics"]).strip()[:1200] if isinstance(raw.get("lyrics"), str) and not narrated and raw.get("music") else "")}
    if narrated:
        cap = budget(caps, [n["gender"] for n in nars]); got = raw.get("lines") if isinstance(raw.get("lines"), list) else []
        for k in range(total):
            e = got[k] if k < len(got) else {}; e = e if isinstance(e, dict) else {"text": e}; sp = e.get("speaker") if e.get("speaker") in {n["id"] for n in nars} else (nars[k % len(nars)]["id"] if nars else "")
            out["lines"].append({"speaker": sp, "emotion": str(e.get("emotion") or "")[:20], "text": _cut(e.get("text") or "", cap)})
    return out


def plan(cfg, caps, query, seconds, refs=None, facts=""):
    """One call to the local model."""
    n = max(1, min(MAX_SEGMENTS, math.ceil(float(seconds) / clip_seconds(caps) - 0.02))); refs = refs or []
    rt = refs_clause(refs)
    user = f"Request: {query}\n\n" + (f"Facts looked up for this request (use them, invent no others):\n{facts}\n\n" if facts else "") + PLAN_ASK.format(refs=rt, budget=budget(caps, ["male", "female"]), seconds=seconds, clips=n)
    return normalize(llm.ask_json(cfg["llm"], "You plan seamless short videos.", user, temperature=float((cfg.get("takes") or {}).get("plan_temperature", 0.15)), max_tokens=2500, check=lambda o: None if isinstance(o, dict) else "answer with a JSON object"), seconds, caps, bool(refs), fallback=query)


def schedule(plan):
    """Rounds of clips: round r holds clip r of every take that has one, so the two big models are loaded once per round, not once per clip."""
    flat, k = [], 0
    for t, tk in enumerate(plan["takes"]):
        for s in range(tk["segments"]): flat.append({"take": t, "seg": s, "motion": plan["motions"][k]}); k += 1
    return [[c for c in flat if c["seg"] == r] for r in range(max(c["seg"] for c in flat) + 1)]


def wan_cfg(cfg, caps, aspect="16:9"):
    """(config for wan.animate, (width, height)): the [takes] section's size, steps, speed LoRAs and high-noise LoRA strength when it has them, else the director path's."""
    import copy
    c = copy.deepcopy(cfg); t = cfg.get("takes") or {}
    if t.get("wan_steps"): c["wan"]["steps"] = int(t["wan_steps"])
    for k in ("lora_hi", "lora_lo"):
        if t.get(k): c["wan"][k] = t[k]
    if t.get("hi_lora_strength"): c["wan"]["lora_hi_strength"] = float(t["hi_lora_strength"])
    size = (int(t["wan_width"]), int(t["wan_height"])) if t.get("wan_width") and t.get("wan_height") else tuple(caps["video"]["sizes"][aspect]["wan"])
    return c, size


def last_frame(src, dst):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-sseof", "-0.12", "-i", str(src), "-update", "1", "-frames:v", "1", str(dst)], check=True); return dst


CHAIN_MODES = ("auto", "svi", "frame")


class Clips(dict):
    """{take: [clip paths]} plus `skip`: the frames at the start of every clip after a take's first that replay the previous clip's end (the SVI overlap; 0 for last-frame chaining)."""
    skip = 0



def chain_mode(cfg, arg=None):
    """The chaining mode: the argument, else [takes] chain, else "auto" (SVI when the box has it, else last-frame chaining)."""
    m = arg or (cfg.get("takes") or {}).get("chain") or "auto"
    if m not in CHAIN_MODES: raise ValueError(f"chain must be one of {', '.join(CHAIN_MODES)}, not {m!r}")
    return m


def chain(cfg, caps, plan, first, d, log, tag="tk", aspect="16:9", mode=None, on_clip=None):
    """{take: [clip paths]}. "svi": every clip of a take is anchored to the take's picture plus the last latent frame of the previous clip (no decay measured over 8 clips, wan_svi.py);
    "frame": clip 0 of a take starts from its picture, every later clip from the last frame of the one before (colour and noise build up past ~20 s); "auto": svi when the box has it, else frame."""
    mode = chain_mode(cfg, mode); c2, size = wan_cfg(cfg, caps, aspect); d = Path(d)
    if mode in ("auto", "svi"):
        try: wan_svi.check(c2, c2["wan"]); mode = "svi"
        except comfy.ComfyError as e:
            if mode == "svi": raise
            log(f"  SVI is not available on the box ({str(e)[:100]}): using last-frame chaining"); mode = "frame"
    if mode == "svi":
        by = {t: [] for t in range(len(plan["takes"]))}
        for rnd in schedule(plan):
            for c in rnd: by[c["take"]].append(c["motion"])
        out = Clips({t: wan_svi.chain(c2, caps, first[t], ms, d, size, log, tag=f"{tag}t{t}", seed=1000 + 100 * t, prefix=f"clip_t{t}_s", on_clip=on_clip) for t, ms in by.items()}); out.skip = wan_svi.overlap_frames(1); return out
    start = {t: Path(p) for t, p in first.items()}; clips = Clips({t: [] for t in range(len(plan["takes"]))})
    for r, rnd in enumerate(schedule(plan)):
        shots = [{"i": n, "image": str(start[c["take"]]), "motion": c["motion"]} for n, c in enumerate(rnd, 1)]
        out = {n: d / f"clip_t{c['take']}_s{c['seg']}.mp4" for n, c in enumerate(rnd, 1)}
        wan.animate(c2, caps, shots, size, f"{tag}r{r}", lambda i: out[i], log)
        for n, c in enumerate(rnd, 1):
            if on_clip: on_clip(c["seg"])
            clips[c["take"]].append(out[n])
            if c["seg"] + 1 < plan["takes"][c["take"]]["segments"]: start[c["take"]] = Path(last_frame(out[n], d / f"take{c['take']}_seg{c['seg']}_last.png"))
    return clips


def line_starts(clip_durs, audio_durs, lead, tail):
    """When each line starts: at its clip's start plus the lead-in, but never before the previous line has ended."""
    starts, t, prev_end = [], 0.0, 0.0
    for c, a in zip(clip_durs, audio_durs):
        s = max(t + lead, prev_end + tail if starts else 0.0); starts.append(round(s, 3)); prev_end = s + a; t += c
    return starts


def audio_graph(starts, ducked=False, tempos=None):
    ms = [f"[{k}:a]atempo={(tempos[k - 1] if tempos else 1.0):.3f},adelay={int(round(s * 1000))}|{int(round(s * 1000))},loudnorm=I=-16:TP=-1.5:LRA=11[a{k}]" for k, s in enumerate(starts, 1)]
    return ";".join(ms) + ";" + "".join(f"[a{k}]" for k in range(1, len(starts) + 1)) + f"amix=inputs={len(starts)}:duration=longest:normalize=0[a]"


def pick_music(cfg, mood):
    """A track for the mood; when none fits, a random track of the library (background music, never vocals); none when there is no library or no music is wanted."""
    if not mood: return None
    lib = music.load_library(cfg)
    if not lib: return None
    return music.choose(cfg, {"mood": mood}) or random.choice(lib)


def _dur(f): return video._dur(f)


def _picture_refs(text, n_refs):
    nums = []
    for m in re.findall(r"reference image (\d+)", text, flags=re.I):
        k = int(m)
        if 1 <= k <= n_refs and k not in nums: nums.append(k)
    return nums[:2]                                  # the measured cap of two reference images per picture


def picture_refs(text, n_refs):
    """(photo numbers, picture text): the photos the planner named; when it named none, the first two photos are attached anyway and the text says the subjects look like them."""
    nums = _picture_refs(text, n_refs)
    if nums or not n_refs: return nums, text
    nums = list(range(1, min(n_refs, 2) + 1))
    return nums, text + " The subjects look exactly like those in " + " and ".join(f"reference image {k}" for k in nums) + "."


def choose_photos(subjects, max_refs=2):
    """Which reference photos to send (1-based numbers): as FEW as cover everyone, the director path's rule (more references made pictures worse: duplicated people, the photos' own backgrounds). subjects = what each photo shows,
    [[{"kind"?, "at"?, "look"?}, ...], ...]. For each kind (people first, then animals, then objects) the photo that shows the most of them; a photo that shows no one is never chosen; at most `max_refs`."""
    best = {}
    for n, subs in enumerate(subjects, 1):
        counts = {}
        for s in subs or []: k = s.get("kind") or "person"; counts[k] = counts.get(k, 0) + 1
        for k, c in counts.items():
            if k not in best or c > best[k][0]: best[k] = (c, n)
    order = []
    for k in sorted(best, key=lambda k: ({"person": 0, "animal": 1, "object": 2}.get(k, 3), k)):
        if best[k][1] not in order: order.append(best[k][1])
    return order[:max(1, max_refs)] if order else []


def refs_clause(refs):
    """What the planner is told about the chosen photos: who is where in each, and that every photographed subject is named in the picture text with its position, like the director path ("Ann (left in reference image 1)")."""
    if not refs: return ""
    def one(r):
        people = r.get("people") or []; where = "; ".join(f"{p.get('at') or 'center'}: {p.get('look', '')}" for p in people if p.get("look")) if len(people) > 1 else (people[0].get("look") if people else "")
        return f"reference image {r['number']} shows " + (where or r.get("look") or r.get("kind", ""))
    return (", and every photographed subject must be named in the picture text with where to find it, as Name (left in reference image 1), using left, right or center (a subject alone in its photo needs no position) (" + "; ".join(one(r) for r in refs) + ")")


def closer_text(failures):
    """One generic sentence asking for a closer framing of the subjects that were too small in a picture (by kind of reference photo)."""
    parts = []
    for f in failures or []:
        t = {"person": "Framed closer, from the chest up, so the faces are large.", "animal": "Framed closer, so the animal's head is large in the frame."}.get(f["kind"]) or f"The {str(f['name']).removeprefix('the ')} fills most of the frame width."
        if t not in parts: parts.append(t)
    return (" " + " ".join(parts)) if parts else ""


def fit_prompt(scene, extra, image_text, cap=490):
    """scene + extra sentences + the no-text clause, never over `cap` characters: only the scene text is shortened (at a word boundary) to make room."""
    tail = (extra or "") + (", " + image_text if image_text else ""); room = cap - len(tail)
    if len(scene) > room: scene = scene[:max(0, room)].rsplit(" ", 1)[0].rstrip(" ,;.")
    return scene + tail


def join_filter(n, frames, fps, skip):
    """ffmpeg filter that fades n clips of `frames` frames into one, each fade across the `skip` overlap frames (None for one clip)."""
    if n < 2: return None
    parts, length = [], frames
    for k in range(1, n):
        a = "[0:v]" if k == 1 else f"[x{k - 1}]"; parts.append(f"{a}[{k}:v]xfade=transition=fade:duration={skip / fps}:offset={(length - skip) / fps}[x{k}]"); length += frames - skip
    return ";".join(parts)


def nominal_durs(n, frames, fps, skip): return [frames / fps] + [(frames - skip) / fps] * (n - 1)


def _join(clips, dst, frames, fps, skip):
    g = join_filter(len(clips), frames, fps, skip)
    subprocess.run(["ffmpeg", "-v", "error", "-y", *[x for c in clips for x in ("-i", str(c))], "-filter_complex", g, "-map", f"[x{len(clips) - 1}]", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "12", "-preset", "fast", str(dst)], check=True)


def _convert(src, dst, caps, aspect):
    v = caps["video"]; ow, oh = v["sizes"][aspect]["out"]
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", f"minterpolate=fps={v['out_fps']}:mi_mode=mci:mc_mode=aobmc:vsbmc=1,scale={ow}:{oh}:flags=lanczos", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", str(dst)], check=True)


def _storyboard(job, cfg, caps, p):
    """The voice worker's input: one entry per clip that has a line (reference recording and delivery per narrator when there are several)."""
    nars = p["narrators"]; refs = voices.require_refs(cfg, nars) if nars else {}; gender = {n["id"]: n["gender"] for n in nars}; shots = []
    for k, e in enumerate(p["lines"], 1):
        if not e["text"]: continue
        s = {"i": k, "narration": e["text"]}
        if nars:
            ex, cf = voices.emotion_params(cfg.get("emotions"), e["emotion"], cfg["voice"]["exaggeration"], cfg["voice"]["cfg_weight"])
            s.update(speaker=e["speaker"], voice_ref=refs[gender.get(e["speaker"], nars[0]["gender"])], exaggeration=ex, cfg_weight=cf)
        shots.append(s)
    video.vdir(job); job.write("video/storyboard.json", {"narrated": True, "shots": shots}); return [s["i"] for s in shots]


def run(job, cfg, caps, seconds, aspect="16:9", chain_arg=None, pictures_only=False):
    """The whole path for one job: refs -> plan -> (voice on the CPU) || (pictures, chained clips on the 3090) -> assemble with narration and music. Returns the video's path."""
    from . import pipeline
    req = job.state["request"]; query = req["query"]; log = job.log; d = job.dir / "takes"; d.mkdir(exist_ok=True)
    refs, cleans, subjects, orig_numbers = [], [], [], []
    if job.reference_paths():
        subjects = director.describe_photos(job, cfg, query)
        chosen = choose_photos(subjects)                                                  # as few photos as cover everyone, each person tagged with where they are in it
        log(f"  reference photos sent: {chosen} of {len(subjects)}")
        for k, subs in enumerate(subjects, 1):
            if subs and k in chosen: refs.append({"number": k, "kind": subs[0].get("kind", "person"), "what": subs[0].get("what", ""), "look": ", ".join((x.get("what") or x.get("kind") or "person") + ": " + x.get("look", "") for x in subs)[:160], "people": subs})
        cleans = director.clean_references(cfg, {"references": job.reference_paths()}, {"characters": [{"photos": [r["number"]]} for r in refs]}, subjects)
        orig_numbers = [r["number"] for r in refs]; refs = [dict(r, number=j) for j, r in enumerate(refs, 1)]           # the planner and the picture see only the chosen photos, numbered in the order they are sent
    pipeline.plan(job, cfg, caps); facts = ""; seconds = resolve_seconds(job.read("plan.json"), seconds)
    if length_note(seconds, caps): log("  " + length_note(seconds, caps))                      # the same planner as the director path decides whether facts must be looked up (and how)
    if job.read("plan.json").get("needs_web"): pipeline.do_research(job, cfg, caps); facts = director._facts(job.read("research.json"))
    p = plan(cfg, caps, query, seconds, refs, facts); job.write("takes_plan.json", p)
    log(f"  plan: {len(p['takes'])} take(s), {sum(t['segments'] for t in p['takes'])} clip(s), narrated={p['narrated']}, music={p['music']}")
    ids = _storyboard(job, cfg, caps, p) if p["narrated"] and any(e["text"] for e in p["lines"]) else []
    base = cfg["comfy"]["url"]; w, h = pipeline.picture_size(cfg, caps, {"aspect": aspect, "video": True}); pool = ThreadPoolExecutor(1)
    fv = pool.submit(video.voice, job, cfg, caps) if ids else None
    if ids: progress.stage("voice", "running")
    first = {}; track = None
    with guard.gpu_lock(log=log):
        comfy.preflight(base, cfg["comfy"]); comfy.wait_until_free(base, log=log)
        if not pictures_only: track = music.make(cfg, p["music"], p.get("lyrics", ""), seconds, d, log, fallback=lambda mood: pick_music(cfg, mood))          # first: ACE-Step needs 12-15 GB, so before ComfyUI loads anything for this job
        names = {}
        if refs:
            photos = job.reference_paths()
            for c in cleans:
                k = c["number"]; orig = comfy.upload(base, photos[k - 1].read_bytes(), f"tk_orig_{job.id[:20]}_{k}{photos[k - 1].suffix}")
                try:
                    png, secs = comfy.generate_image(base, cfg["comfy"], ", ".join(x for x in (c["prompt"], cfg["policy"].get("image_text")) if x), w, h, int(fingerprint([job.id, "clean", k]), 16) % 2**31, refs=[orig])
                    (d / f"clean{k}.png").write_bytes(png); photos[k - 1] = d / f"clean{k}.png"; log(f"  clean reference of photo {k} in {secs:.1f}s")
                except comfy.ComfyError as e: log(f"  clean reference of photo {k} failed ({str(e)[:80]}): the original photo is used")
            names = {j: comfy.upload(base, photos[o - 1].read_bytes(), f"tk_ref_{job.id[:20]}_{j}{photos[o - 1].suffix}") for j, o in enumerate(orig_numbers, 1)}       # only the chosen photos, numbered in the order they are sent
        progress.stage("images", "running"); progress.update(pictures_total=len(p["takes"]), pictures_done=0)
        for t, tk in enumerate(p["takes"]):
            nums, ptext = picture_refs(tk["picture"], len(names)); kw = {"refs": [names[k] for k in nums]} if nums else {}
            prompt = fit_prompt(ptext, "", cfg["policy"].get("image_text"))
            checking = (cfg.get("pipeline") or {}).get("picture_check", True); tcfg = cfg.get("takes") or {}; extra = ""
            floors = {k: float(tcfg.get(f"min_subject_pct_{k}", d)) for k, d in (("person", 8), ("animal", 8), ("object", 50))}
            size_subs = [{"kind": r["kind"], "name": r.get("what") or r["kind"]} for r in refs if r["number"] in nums] if tcfg.get("subject_size_check", True) else []
            for attempt in range(1 + int((cfg.get("takes") or {}).get("picture_retries", 2)) if checking else 1):
                if extra: prompt = fit_prompt(ptext, extra, cfg["policy"].get("image_text"))
                png, secs = comfy.generate_image(base, cfg["comfy"], prompt, w, h, int(fingerprint([job.id, "take", t, attempt]), 16) % 2**31, **kw); (d / f"take{t}.png").write_bytes(png); log(f"  picture of take {t + 1} in {secs:.1f}s" + (" (redrawn)" if attempt else ""))
                if not checking: break
                subs = [{"name": r["what"], "look": r["look"]} for r in refs if r["number"] in nums and r["kind"] in ("animal", "object") and r["what"]]
                try: ok, problems = verify.check_picture(cfg["llm"], png, {"place": tk["picture"][:160], "pose": tk["picture"], **({"subjects": subs} if subs else {})})
                except Exception as e: log(f"    check of take {t + 1} skipped ({str(e)[:80]})"); break                 # noqa: BLE001
                try: small = verify.check_size(cfg["llm"], png, size_subs, floors) if size_subs else []
                except Exception: small = []                                        # noqa: BLE001
                problems += [f"{f['name']} is {f['pct']:.0f}% of the frame width, needs {f['floor']:.0f}%" for f in small]; ok = ok and not small
                log(f"    check of take {t + 1}: " + ("matches" if ok else "; ".join(problems)[:200]))
                if ok: break
                if small: extra = closer_text(small)
            first[t] = d / f"take{t}.png"; progress.update(pictures_done=t + 1)
        if pictures_only: return [first[t] for t in sorted(first)]                                      # a preview: the planner's pictures, no clips
        progress.stage("images", "done"); progress.stage("clips", "running"); n_clips = sum(t["segments"] for t in p["takes"]); done = [0]; progress.update(shots_total=n_clips, shots_done=0)
        def on_clip(_k=None): done[0] += 1; progress.update(shots_done=min(done[0], n_clips))
        clips = chain(cfg, caps, p, first, d, log, tag=job.id[-12:].replace("-", ""), aspect=aspect, mode=chain_arg, on_clip=on_clip); progress.stage("clips", "done")
    if fv: fv.result(); progress.stage("voice", "done")
    progress.stage("video", "running")
    segs, cdur = [], []; v = caps["video"]                                      # one file per take when its clips overlap (faded together), else one per clip
    for t in range(len(p["takes"])):
        cl = clips[t]
        if clips.skip and len(cl) > 1:
            j = d / f"join_t{t}.mp4"; _join(cl, j, v["frames"], v["wan_fps"], clips.skip); o = d / f"seg_t{t}.mp4"; _convert(j, o, caps, aspect); segs.append(o); cdur += nominal_durs(len(cl), v["frames"], v["wan_fps"], clips.skip)
        else:
            for s, c in enumerate(cl): o = d / f"seg_t{t}_s{s}.mp4"; _convert(c, o, caps, aspect); segs.append(o); cdur.append(_dur(o))
    (d / "list.txt").write_text("".join(f"file '{x.name}'\n" for x in segs)); silent = d / "silent.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(d / "list.txt"), "-c", "copy", str(silent)], check=True)
    cur = silent; pad = caps["padding"]
    if ids:
        vd = video.vdir(job); adur = [(_dur(vd / f"say{k}.wav") if k in ids else 0.0) for k in range(1, len(cdur) + 1)]
        starts = line_starts(cdur, adur, pad["lead_seconds"], pad["tail_seconds"]); use = [k for k in range(len(cdur)) if (k + 1) in ids]
        tempos = [min(caps["video"]["max_tempo"], max(1.0, adur[k] / max(0.5, cdur[k] - pad["lead_seconds"]))) for k in use]
        with_voice = d / "voiced.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(silent), *[x for k in use for x in ("-i", str(vd / f"say{k + 1}.wav"))], "-filter_complex", audio_graph([starts[k] for k in use], tempos=tempos), "-map", "0:v", "-map", "[a]",
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-t", f"{_dur(silent):.3f}", str(with_voice)], check=True); cur = with_voice
    out = job.dir / "video.mp4"
    if track:
        mc = cfg.get("music") or {}; video.mix_music(cur, Path(track["path"]), out, bool(ids), float(mc.get("level_lufs", -26.0)) if ids else float(mc.get("solo_lufs", -16.0)), bool(mc.get("duck", True))); log(f"  music: {track['id']}")
    else: out.write_bytes(cur.read_bytes())
    video.fit_size(out, int(cfg["limits"]["max_video_mb"] * 1024 * 1024))
    job.write("video.json", {"path": str(out), "seconds": round(_dur(out), 1), "mb": round(out.stat().st_size / 1e6, 1), "takes": len(p["takes"]), "clips": len(cdur), "narrated": bool(ids), **({"music": track["id"]} if track else {})}); return out
    progress.stage("video", "done")
