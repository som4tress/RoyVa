"""The asset path ([director] assets, img_video/filmset.py): every character and every place is made ONCE, and each shot's picture is composed from those pictures by Qwen-Image-Edit.
What must hold, and what each one cost when it did not (measured 2026-11-27): a photographed character is CROPPED out of their photo, never redrawn (a redraw invented a different face);
what the request adds to that person is put on their asset by its one edit, so every shot inherits it; the compose prompt NAMES each picture slot and never describes what it already shows
(describing Picture 1 overrode the plate); and a frame whose character is not the same creature as its reference is rejected and composed again.
The 3090 is mocked throughout: only ffmpeg and the graphs posted to ComfyUI are real."""
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import comfy, config, director, filmset, llm, pipeline
from img_video.jobs import Job
from test_director_cast import CAPS, SCENE, make_fake

CFG, _ = config.load()                       # the shipped config: [director] assets on, with the [edit] model
CFG["limits"] = dict(CFG["limits"], image_prompt_chars=1000, hard_prompt_chars=1000)

PLATE = "A long asphalt race track with empty grandstands under a grey morning sky, pit buildings far behind and a chequered line on the ground."
PLACES = [{"id": "track", "name": "the race track", "plate": PLATE}]
GLOVES = "wearing black leather gloves"
PHOTO_CHAR = {"id": "hus", "name": "Husband", "origin": "named", "role": "the driver", "main": True, "in": ["1.1"], "stated_look": GLOVES}
DRAWN_CHAR = {"id": "pal", "name": "Pal", "origin": "invented", "role": "the mechanic"}
LOOKS = {"hus": "bearded man, white shirt", "pal": "tall woman, red overalls"}
ACTION = "The two stand side by side, talking, facing the camera"
CLAUSE = CFG["policy"]["image_text"]      # [policy] image_text, appended to every picture prompt this path posts
SOLO = json.dumps({"subjects": [{"at": "only", "look": "bearded man, white shirt"}]})
BOXES = json.dumps({"boxes": [{"name": "Husband", "box": [100, 100, 500, 900]}]})


def good_check(names): return json.dumps({"same": {n: True for n in names}, "strangers": 0, "place_ok": True, "cut_off": False, "figures": len(names), "twinned": False, "identified": {n: True for n in names}})


def twin_check(names):
    """What the model says about a frame holding one subject TWICE: every reference matches and nothing is a stranger (the second copy IS a reference), which is exactly why
    "strangers" could not see it - job 20261128-144809 shot 1 shipped two Harry Potters as clean."""
    return json.dumps({"same": {n: True for n in names}, "strangers": 0, "place_ok": True, "cut_off": False, "figures": len(names) + 1, "twinned": True, "identified": {n: True for n in names}})


def bad_check(names, who): return json.dumps({"same": {n: (n != who) for n in names}, "strangers": 0, "place_ok": True, "cut_off": False, "identified": {n: True for n in names}})


def hidden_check(names, who):
    """Every subject matches its reference, nothing is a stranger, nothing is cut off by the top edge - and yet the frame shows only a DETAIL of `who`.
    Measured 2026-11-28 (job 20261128-181602 clip 6): the writer asked for a close-up on intertwined hands, the keyframe obeyed with both heads out of frame,
    it passed as clean, and Wan - with no face to preserve - ended the clip on two different people."""
    return json.dumps({"same": {n: True for n in names}, "strangers": 0, "place_ok": True, "cut_off": False,
                       "figures": len(names), "twinned": False, "identified": {n: (n != who) for n in names}})


def asset_check(how_many=1, plain=True, matches=True): return json.dumps({"how_many": how_many, "plain": plain, "matches": matches})


_PNG = {}


def png_bytes(color="red", w=160, h=120):
    """A real PNG: crop, plate_for and check_sheet all run ffmpeg on these, and fake bytes would make every one of them fail inside a swallowed except."""
    key = (color, w, h)
    if key not in _PNG:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.png"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s={w}x{h}", "-frames:v", "1", str(p)], check=True)
            _PNG[key] = p.read_bytes()
    return _PNG[key]


COLORS = ("red", "green", "blue", "yellow", "white", "orange", "navy", "olive")


def fake_writer(characters, shot_chars, places=PLACES, shot_places=None, framings=None, action=ACTION, set_text=""):
    """The shared fake director, plus what the asset path asks for: the places and each shot's place and framing."""
    base = make_fake(characters, shot_chars, appearance=LOOKS)
    n = len(shot_chars); pls = shot_places or [places[0]["id"] if places else ""] * n; frs = framings or ["medium"] * n

    def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        if "before anything is drawn. First" in system:
            o = {"kind": "story", "intent": "i", "audience": "a", "characters": copy.deepcopy(characters), "rules": ["r"], "open_details": ["d"], "title": "T", "narration_voice": "a neutral narrator",
                 "places": copy.deepcopy(places), "set": set_text,
                 "shot_list": [{"topic": f"t{i + 1}", "purpose": "p", "characters": shot_chars[i], "place": pls[i], "framing": frs[i]} for i in range(n)]}
        elif "ONE shot" in system:
            o = {"rules_applied": "r", "scene": {**SCENE, "subject": action}, "caption": "cap", "motion": "slow pan", "narration": f"line {user.count('Now shot')}"}
        else:
            return base(c, system, user, temperature, max_tokens, check, attempts)
        err = check(o) if check else None
        if err and ("repeats line" in err or "places must" in err): err = check(o)      # the writer keeps its answer; both of these are asked only once
        assert err is None, err
        return o
    return fake


def vision(photo=SOLO, boxes=BOXES, checks=None, assets=None):
    """The local vision model: what the photo shows, where the people are in it, whether one asset is a single subject on a plain background, and the verdict on each candidate frame
    (each queue in order; its last answer repeats)."""
    seq = list(checks or []); ass = list(assets or [])
    asked = []

    def ask(c, png, text, temperature=0.1, max_tokens=700, json_mode=False):
        asked.append(text)
        if "Locate every subject" in text: return boxes
        if "This single picture" in text: return ass.pop(0) if len(ass) > 1 else (ass[0] if ass else asset_check())
        if "reference subject picture" in text: return seq.pop(0) if len(seq) > 1 else (seq[0] if seq else good_check(["Husband", "Pal"]))
        return photo
    ask.asked = asked
    return ask


_DIRS = []


def tearDownModule():
    for d in _DIRS: shutil.rmtree(d, ignore_errors=True)


def run_director(characters, shot_chars, cfg=None, photo=True, subjects=SOLO, **kw):
    """The director alone; returns (the job, kept on disk for the picture stage, items.json, the messages it fed the picture stage)."""
    msgs = []
    d = tempfile.mkdtemp(); _DIRS.append(d); (Path(d) / "jobs").mkdir()
    job = Job.create(Path(d) / "jobs", {"query": f"a video of them, {GLOVES}", "count": len(shot_chars), "aspect": "16:9", "video": True})      # "add" keeps only what the USER wrote
    if photo:
        p = Path(d) / "me.png"; p.write_bytes(png_bytes("white", 200, 300)); job.add_references([p])
    job.write("plan.json", {"count": len(shot_chars), "needs_web": False, "research_questions": [], "tone": "t", "narrated": True}); job.write("research.json", [])
    with mock.patch.object(llm, "ask_json", fake_writer(characters, shot_chars, **kw)), mock.patch.object(llm, "ask_about_image", side_effect=vision(photo=subjects)):
        director.direct(job, cfg or CFG, CAPS, feed=msgs.append)
    return job, job.read("items.json"), msgs


def prompt_of(wf):
    return next((str(n["inputs"].get("prompt") or "") for n in wf.values() if str(n.get("class_type", "")).startswith("TextEncodeQwenImage") and n["inputs"].get("prompt")), "")


def fake_matte(cfg, src, dst, log=lambda m: None, info=None):
    """What the matting worker leaves behind: the subject on a plain grey canvas of the crop's OWN size (that size is what the one edit is sized from, so it has to be real).
    Mocked by default in every test here, the way the 3090 is: the real worker is a venv of its own and 0.3 s of CPU per call.
    `info` carries back how much subject lies on each edge; a clean cut-out touches none of them."""
    w, h = filmset.size_of(src)
    dst.write_bytes(png_bytes("gray", w, h))
    if info is not None: info["edges"] = {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}
    return 0.1


def cut_matte(edge="right", share=0.515):
    """A matting worker whose cut-out lies along one edge: the crop rectangle ran through the subject. 0.515 is the measured right edge of the headless asset of 2026-11-28."""
    def m(cfg, src, dst, log=lambda m: None, info=None):
        fake_matte(cfg, src, dst, log)
        if info is not None: info["edges"] = {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0, edge: share}
        return 0.1
    return m


def fake_inspect(cfg, src, sat=0.6, detail=0.3, ink=0.2, edges=None):
    """What filmset.inspect measures on a drawn asset: a plain grey frame, the subject nowhere near an edge.
    Mocked by default like the 3090 and the matting venv: the real one is a subprocess, and the test fixtures are flat colour swatches."""
    return {"sat": sat, "detail": detail, "ink": ink, "ink_box": [120.0, 80.0, 880.0, 920.0],
            "ink_edges": edges or {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}}


def cut_inspect(edge="bottom", share=0.975):
    """A drawn asset that runs off its own frame: whatever CHAR_PROMPT asked for, the model framed it like a portrait."""
    return lambda cfg, src: fake_inspect(cfg, src, edges={"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0, edge: share})


def scene_inspect(cfg, src):
    """A drawn asset whose background is a SKY, not the plain grey it was asked for (the rainbow: sat 75.2)."""
    return fake_inspect(cfg, src, sat=75.2)


def run_pictures(job, cfg=None, checks=None, boxes=BOXES, fail=None, assets=None, matte=fake_matte, inspect=fake_inspect):
    """The picture stage with the 3090 mocked at comfy.run, so the real graphs (and the real prompts in them) are what the test sees.
    `fail` is a test on the graph's prompt: the box refuses that render, which is how a dead asset or a dead plate is played back."""
    graphs, uploads = [], []

    def run(base, wf, timeout=600, poll=1.0):
        graphs.append(wf)
        if fail and fail(prompt_of(wf)): raise comfy.ComfyError("the box refused this one")
        return png_bytes(COLORS[len(graphs) % len(COLORS)])
    look = vision(boxes=boxes, checks=checks, assets=assets)
    with mock.patch.object(comfy, "preflight"), mock.patch.object(comfy, "wait_until_free"), mock.patch.object(comfy, "edit_preflight"), \
         mock.patch.object(comfy, "run", side_effect=run), mock.patch.object(comfy, "upload", side_effect=lambda base, data, name: uploads.append((name, data)) or name), \
         mock.patch.object(filmset, "matte", side_effect=matte), mock.patch.object(filmset, "inspect", side_effect=inspect), \
         mock.patch.object(llm, "ask_about_image", side_effect=look):
        render = pipeline._images(job, cfg or CFG, CAPS, pipeline.ListSource(job))
    return {"graphs": graphs, "uploads": uploads, "render": render, "asked": look.asked,
            "t2i": prompts(graphs, "TextEncodeQwenImage21"), "edit": prompts(graphs, "TextEncodeQwenImageEditPlus")}


def prompts(graphs, cls): return [n["inputs"]["prompt"] for g in graphs for n in g.values() if n.get("class_type") == cls and n["inputs"].get("prompt")]


class TheDirectorPlansTheAssets(unittest.TestCase):
    def test_the_places_and_each_shots_place_framing_and_action_reach_the_picture_stage(self):
        _, it, msgs = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]], framings=["wide", "close"])
        self.assertEqual([m[0] for m in msgs][:2], ["assets", "style"])                       # known before the first shot, like the portraits of the old path
        spec = msgs[0][1]; self.assertEqual(it["assets"], spec)
        self.assertEqual([p["id"] for p in spec["places"]], ["track"]); self.assertEqual(spec["places"][0]["plate"], PLATE)
        self.assertEqual([x["film"]["framing"] for x in it["items"]], ["wide", "close"])
        self.assertEqual([x["film"]["place"] for x in it["items"]], ["track", "track"])
        self.assertEqual([x["film"]["who"] for x in it["items"]], [["hus", "pal"], ["hus"]])
        self.assertEqual(it["items"][0]["film"]["action"], ACTION.rstrip(".") + ".")                             # the scene's subject is the action; the place and the clothes come from the pictures

    def test_a_photographed_character_carries_their_photo_and_what_the_request_adds_a_drawn_one_carries_their_look(self):
        _, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]])
        hus, pal = it["assets"]["characters"]
        self.assertEqual((hus["photo"], hus["person"], hus["add"]), (1, 1, GLOVES)); self.assertTrue(hus["look"])      # a cropped subject also carries the words that say what it IS
        self.assertIn("red overalls", pal["look"]); self.assertNotIn("photo", pal)
        self.assertEqual(it["assets"]["look"], "anime")                                        # the look only: the palette and the lighting would fight "keep the place of Picture 1"

    def test_at_most_two_characters_are_put_in_one_shot_because_picture_1_is_the_place(self):
        third = {"id": "kid", "name": "Kid", "origin": "invented", "role": "the kid"}
        _, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR, third], [["hus", "pal", "kid"], ["hus"]])
        self.assertEqual(it["items"][0]["film"]["who"], ["hus", "pal"]); self.assertEqual(len(it["assets"]["characters"]), 3)      # all three still get an asset

    def test_the_portraits_clean_references_and_narrow_check_of_the_old_path_are_not_used_as_well(self):
        _, it, msgs = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus", "pal"]])
        for k in ("portraits", "cleans"): self.assertNotIn(k, it)
        self.assertNotIn("portraits", [m[0] for m in msgs]); self.assertTrue(all("expect" not in x for x in it["items"]))

    def test_the_switch_off_leaves_the_old_path_with_its_portraits_and_its_check(self):
        off = copy.deepcopy(CFG); off["director"] = dict(off["director"], assets=False)
        _, it, msgs = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus", "pal"]], cfg=off)
        self.assertNotIn("assets", it); self.assertTrue(all("film" not in x for x in it["items"]))
        self.assertTrue(all("expect" in x for x in it["items"])); self.assertIn("portraits", it)

    def test_a_writer_that_gives_no_places_is_asked_once_and_then_the_video_is_drawn_the_old_way(self):
        """The places are asked for in the same call as the shot list. Failing the job over them would kill videos that used to work, so it is asked once and the old path takes over."""
        _, it, msgs = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus", "pal"]], places=[])
        self.assertNotIn("assets", it); self.assertTrue(all("film" not in x for x in it["items"]))
        self.assertIn("portraits", it); self.assertTrue(all("expect" in x for x in it["items"]))      # the old path, whole: portraits and the narrow check

    def test_an_unknown_or_missing_place_falls_back_instead_of_leaving_a_shot_with_no_plate(self):
        an = {"places": [{"id": "Track One", "name": "the track", "plate": PLATE}, {"id": "nope", "name": "x"}],
              "shot_list": [{"place": "track_one"}, {"place": "ghost"}, {}]}
        filmset.norm_places(an, 3)
        self.assertEqual([p["id"] for p in an["places"]], ["track_one"])                        # a place without a plate is dropped
        self.assertEqual([s["place"] for s in an["shot_list"]], ["track_one"] * 3); self.assertEqual([s["framing"] for s in an["shot_list"]], ["medium"] * 3)


class AssetsAreMadeOnce(unittest.TestCase):
    def test_a_photographed_character_is_cropped_out_of_the_photo_and_never_drawn(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]])
        r = run_pictures(job)
        self.assertTrue(any("Pal" in p for p in r["t2i"]))                                      # the character without a photo is drawn alone
        self.assertFalse(any("Husband" in p for p in r["t2i"]), r["t2i"])                       # the photographed one is NOT: a redraw invented a different face
        self.assertTrue(any("Locate every subject" in a for a in r["asked"]))      # a photo of a dog has no PERSON to find
        w, h = filmset.size_of(job.dir / "assets" / "char_hus.png")
        self.assertEqual((w, h), (89, 268))                                                     # the box 100..500 x 100..900 of the 200x300 photo, widened by the 6% pad: a cut-out, not the whole photo
        self.assertTrue((job.dir / "assets" / "char_hus_clean.png").is_file())

    def test_what_the_request_adds_to_that_person_lands_on_their_asset_in_its_one_edit(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]])
        r = run_pictures(job)
        clean = [p for p in r["edit"] if p.startswith("Picture 1 shows one subject.")]
        self.assertEqual(len(clean), 1)                                                         # ONE edit, before any shot: every shot then inherits the addition
        self.assertIn(GLOVES, clean[0]); self.assertIn("plain light grey background", clean[0]); self.assertIn("nothing held", clean[0])
        g = next(g for g in r["graphs"] if any(str(n["inputs"].get("prompt", "")).startswith("Picture 1 shows one subject.") for n in g.values()))
        self.assertEqual((g["5"]["inputs"]["width"], g["5"]["inputs"]["height"]), (576, 1720))          # the CROP's own aspect (89x268) at the edit model's ~1 MP: the keyframe size squashed a standing subject into a landscape frame
        self.assertAlmostEqual(576 * 1720 / (CFG["edit"]["width"] * CFG["edit"]["height"]), 1.0, delta=0.02)
        self.assertTrue(all(GLOVES not in p for p in r["t2i"]))

    def test_a_character_without_a_photo_is_drawn_alone_and_every_place_is_drawn_empty(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]])
        r = run_pictures(job)
        pal = next(p for p in r["t2i"] if "Pal" in p)
        self.assertIn("alone, the whole of it in view and nothing cut off", pal); self.assertIn("plain light grey background", pal)      # never "full body, standing": a car has no body
        self.assertIn("anime", pal)
        plate = next(p for p in r["t2i"] if "grandstands" in p)
        self.assertIn("Completely empty of every subject: no people, no animals, no vehicles", plate)      # a car subject was drawn into its own plate by "no people and no animals"
        self.assertEqual(len(r["t2i"]), 2)                                                      # one drawn character, one plate: nothing is made twice

    def test_all_the_qwen_image_work_runs_before_all_the_edit_work_because_a_model_swap_costs_40_s(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]])
        r = run_pictures(job)
        kinds = ["t2i" if any(n.get("class_type") == "TextEncodeQwenImage21" for n in g.values()) else "edit" for g in r["graphs"]]
        self.assertEqual(kinds, sorted(kinds, key=lambda k: k != "t2i"), kinds)

    TWO_SUBJECTS = json.dumps({"subjects": [{"at": "right", "look": "bearded man, white shirt"}, {"at": "left", "look": "short grey hair"}]})
    TWO_BOXES = json.dumps({"boxes": [{"name": "x", "box": [0, 0, 200, 1000]}, {"name": "y", "box": [300, 0, 1000, 1000]}]})

    def test_the_crop_follows_where_that_person_stands_left_to_right_not_the_order_they_were_listed_in(self):
        """The boxes come back sorted by x, the photo descriptions do not: a photo whose people were listed right first used to crop the wrong person onto the character."""
        mate = {"id": "pal", "name": "Pal", "origin": "named", "role": "the mechanic", "in": ["1.2"]}
        job, _, _ = run_director([PHOTO_CHAR, mate], [["hus", "pal"]], subjects=self.TWO_SUBJECTS)
        run_pictures(job, boxes=self.TWO_BOXES)
        self.assertEqual(filmset.size_of(job.dir / "assets" / "char_hus.png")[0], 148)      # listed first but standing on the RIGHT: the second box
        self.assertEqual(filmset.size_of(job.dir / "assets" / "char_pal.png")[0], 42)

    LEANING_BOXES = json.dumps({"boxes": [{"name": "x", "box": [100, 0, 850, 1000]}, {"name": "y", "box": [500, 0, 900, 1000]}]})

    def test_two_subjects_no_rectangle_can_part_share_one_crop_and_one_reference_slot(self):
        """MEASURED 2026-11-28 on the owner's photo: cutting the wider box back to its neighbour took his head off and every shot invented his face.
        Now the pair is cropped WHOLE into one asset, which is what both of them are composed from - one picture, one slot, both names."""
        mate = {"id": "pal", "name": "Pal", "origin": "named", "role": "the mechanic", "in": ["1.2"]}
        job, _, _ = run_director([PHOTO_CHAR, mate], [["hus", "pal"]], subjects=self.TWO_SUBJECTS)
        r = run_pictures(job, boxes=self.LEANING_BOXES)
        self.assertTrue((job.dir / "assets" / "char_hus.png").is_file())
        self.assertFalse((job.dir / "assets" / "char_pal.png").exists())                     # ONE crop of the pair, never two crops that each cut one of them
        log = (job.dir / "log.txt").read_text()
        self.assertIn("cannot be parted by a rectangle", log)
        self.assertIn("shares one crop with Husband", log)
        self.assertIn("WITH the 1 subject(s) it cannot be parted from", log)
        self.assertFalse(any("Pal" in p for p in r["t2i"]), r["t2i"])                        # the one that shares is NEVER drawn from words: its face is in the picture
        comp = [p for p in r["edit"] if "Put " in p]
        self.assertTrue(comp, r["edit"])
        self.assertIn("Picture 2 is Husband and Pal.", comp[0])                              # one slot, named for both and described for neither
        self.assertNotIn("Picture 3", comp[0])
        self.assertIn("Put Husband and Pal into", comp[0])
        self.assertIn("exactly 2 subject(s)", comp[0])

    def test_a_shared_crop_is_checked_for_everyone_it_holds_and_they_are_not_called_strangers(self):
        """The London run of 2026-11-28 reported "1 stranger(s) in the frame" against a perfectly good shared asset, because the asset check always asked "is it ALONE?".
        cost() weighs a stranger heaviest, so on the one-edit path that false failure would have burned every retry for nothing."""
        mate = {"id": "pal", "name": "Pal", "origin": "named", "role": "the mechanic", "in": ["1.2"]}
        job, _, _ = run_director([dict(PHOTO_CHAR, stated_look=""), mate], [["hus", "pal"]], subjects=self.TWO_SUBJECTS)
        r = run_pictures(job, boxes=self.LEANING_BOXES, assets=[asset_check(how_many=2)])
        self.assertTrue(any("2 subjects" in str(q) and "alone" not in str(q) for q in r["asked"]), r["asked"])      # the picture holds two, so two is what it is asked about
        rows = [x for x in job.read("verify.json")["assets"] if x["kind"] == "matte"]
        self.assertEqual((rows[-1]["ok"], rows[-1]["problems"]), (True, []))
        self.assertEqual(rows[-1]["edges"], {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0})

    def test_a_real_stranger_in_a_shared_crop_is_still_caught(self):
        mate = {"id": "pal", "name": "Pal", "origin": "named", "role": "the mechanic", "in": ["1.2"]}
        job, _, _ = run_director([dict(PHOTO_CHAR, stated_look=""), mate], [["hus", "pal"]], subjects=self.TWO_SUBJECTS)
        run_pictures(job, boxes=self.LEANING_BOXES, assets=[asset_check(how_many=3)])
        rows = [x for x in job.read("verify.json")["assets"] if x["kind"] == "matte"]
        self.assertEqual(rows[-1]["problems"], ["1 stranger(s) in the frame"])      # a third subject in a crop of two is still one too many

    def test_a_photo_the_vision_model_cannot_place_is_used_whole_rather_than_redrawn(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]])
        r = run_pictures(job, boxes="not json")
        self.assertFalse(any("Husband" in p for p in r["t2i"]), r["t2i"])
        self.assertFalse((job.dir / "assets" / "char_hus.png").exists())


class ACroppedSubjectIsMattedNotRedrawn(unittest.TestCase):
    """Measured 2026-11-28: the one generative "clean" edit REDRAWS a cropped subject, and a small dark night photo has too little face detail to survive that - a photographed woman came back
    as a visibly different one. The same crop matted (rembg, 0.1 s on the CPU) was unmistakably her. So a crop is now MATTED and stood on grey, and the generative edit is kept only for an addition."""
    NO_ADD = dict(PHOTO_CHAR, stated_look="")            # the request adds nothing to this subject: their photo already shows everything about them

    def test_a_crop_is_matted_and_never_passed_through_the_generative_clean_when_nothing_is_added(self):
        job, it, _ = run_director([self.NO_ADD], [["hus"]])
        self.assertEqual(it["assets"]["characters"][0]["add"], "")
        r = run_pictures(job)
        self.assertEqual([p for p in r["edit"] if p.startswith("Picture 1 shows one subject")], [])      # not one generative edit of the user's own subject
        self.assertFalse((job.dir / "assets" / "char_hus_clean.png").exists())
        matted = job.dir / "assets" / "char_hus_matte.png"
        self.assertTrue(matted.is_file())
        self.assertEqual(dict(r["uploads"])[f"{job.id[:24]}_hus.png"], matted.read_bytes())              # what every shot is composed from IS the matte
        log = (job.dir / "log.txt").read_text(); self.assertIn("matted in 0.1s, pixels untouched", log)
        rows = [x for x in job.read("verify.json")["assets"] if x["kind"] == "matte"]
        self.assertEqual([(x["attempt"], x["ok"], x["kept"]) for x in rows], [(1, True, True)])           # checked like any other asset, made once: rembg is deterministic

    def test_a_matte_the_check_dislikes_is_still_kept_because_the_only_other_way_to_make_it_is_the_redraw(self):
        job, _, _ = run_director([self.NO_ADD], [["hus"]])
        r = run_pictures(job, assets=[asset_check(how_many=2)])
        self.assertEqual([p for p in r["edit"] if p.startswith("Picture 1 shows one subject")], [])
        rows = [x for x in job.read("verify.json")["assets"] if x["kind"] == "matte"]
        self.assertEqual((rows[-1]["ok"], rows[-1]["problems"]), (False, ["1 stranger(s) in the frame"])); self.assertTrue(rows[-1]["kept"])
        self.assertIn("the matte is kept anyway with 1 stranger(s)", (job.dir / "log.txt").read_text())

    def test_a_matte_lying_along_one_edge_says_so_because_the_crop_cut_the_subject_there(self):
        """The failure that shipped as "7 of 7 clean" on 2026-11-28: the crop rectangle took his head off, and no vision model can see that - a headless torso
        honestly IS one subject on a plain background. So it is measured in pixels: subject lying along an edge means the rectangle ran through it."""
        job, _, _ = run_director([self.NO_ADD], [["hus"]])
        run_pictures(job, matte=cut_matte("right", 0.515))
        rows = [x for x in job.read("verify.json")["assets"] if x["kind"] == "matte"]
        self.assertFalse(rows[-1]["ok"])
        self.assertEqual(rows[-1]["problems"], ["the crop ran through the subject (right 52%)"])
        self.assertEqual(rows[-1]["edges"]["right"], 0.515)                                   # the measurement itself is kept, not only the verdict
        self.assertTrue(rows[-1]["kept"])                                                     # still the best asset there is: the alternative is the redraw this path exists to avoid
        self.assertIn("PROBLEM - the crop ran through the subject (right 52%)", (job.dir / "log.txt").read_text())

    def test_an_edge_the_subject_merely_touches_is_not_called_a_cut(self):
        job, _, _ = run_director([self.NO_ADD], [["hus"]])
        run_pictures(job, matte=cut_matte("left", 0.085))                                     # the measured clean neighbour of the same photo: 8.5% of one edge, which is a shoulder, not a cut
        rows = [x for x in job.read("verify.json")["assets"] if x["kind"] == "matte"]
        self.assertEqual((rows[-1]["ok"], rows[-1]["problems"]), (True, []))

    def test_the_generative_edit_still_runs_when_the_request_adds_something_and_it_edits_the_matte(self):
        job, it, _ = run_director([PHOTO_CHAR], [["hus"]])
        self.assertEqual(it["assets"]["characters"][0]["add"], GLOVES)
        r = run_pictures(job)
        clean = [p for p in r["edit"] if p.startswith("Picture 1 shows one subject")]
        self.assertEqual(len(clean), 1); self.assertIn(GLOVES, clean[0])                                 # ONE edit, and it is the only way an addition reaches every shot
        self.assertEqual(dict(r["uploads"])[f"{job.id[:24]}_raw_hus.png"], (job.dir / "assets" / "char_hus_matte.png").read_bytes())      # edited on the MATTE, not on the raw crop
        self.assertTrue((job.dir / "assets" / "char_hus_clean.png").is_file())
        self.assertIn("what the request adds, put on", (job.dir / "log.txt").read_text())

    def test_matting_that_fails_falls_back_to_the_generative_clean_and_says_why(self):
        def dead(cfg, src, dst, log=lambda m: None, info=None): raise filmset.MatteError("rembg is not installed")
        job, _, _ = run_director([PHOTO_CHAR], [["hus"]])
        r = run_pictures(job, matte=dead)
        self.assertEqual(len([p for p in r["edit"] if p.startswith("Picture 1 shows one subject")]), 1)
        self.assertEqual(dict(r["uploads"])[f"{job.id[:24]}_raw_hus.png"], (job.dir / "assets" / "char_hus.png").read_bytes())            # the raw crop: there is no matte
        self.assertIn("matting failed (rembg is not installed); the background is cleaned by the model instead", (job.dir / "log.txt").read_text())

    def test_a_drawn_subject_is_never_matted_because_it_has_no_background_to_remove(self):
        """Two premises died here. The first was "nothing to matte: a drawn asset is already alone on grey" - which was then over-corrected into matting it like a photo. Measured over 29 drawn
        assets on 2026-11-28: rembg has nothing to remove (27 of 29 backgrounds were already the plain grey CHAR_PROMPT asks for) and can only subtract - it deleted a bare tree's every branch,
        welded a hard halo onto smoke, a wire chair and a white cat, and bit a chunk out of a chrome sphere whose reflection matched the backdrop. So the drawn path MEASURES instead of cutting."""
        job, _, _ = run_director([DRAWN_CHAR], [["pal"]], photo=False)
        r = run_pictures(job)
        self.assertEqual(len([p for p in r["t2i"] if "Pal" in p]), 1)
        self.assertFalse(any(p.name.endswith("_matte.png") for p in (job.dir / "assets").iterdir()))      # rembg never touches it
        self.assertEqual(dict(r["uploads"])[f"{job.id[:24]}_pal.png"], (job.dir / "assets" / "char_pal.png").read_bytes())      # what every shot copies is the picture AS DRAWN

    def test_a_drawn_subject_cut_off_by_its_own_frame_is_drawn_again(self):
        """Nothing used to check that a drawn asset was whole, so a half figure became the reference every shot copied - and composing from a half figure is inventing a body, not placing a subject.
        The mask for that test comes from "not the background", which needs no rembg and is reliable exactly because the background is plain."""
        job, _, _ = run_director([DRAWN_CHAR], [["pal"]], photo=False)
        run_pictures(job, inspect=cut_inspect("bottom", 0.975))
        rows = [x for x in job.read("verify.json")["assets"] if x["kind"] == "drawn"]
        self.assertIn("the crop ran through the subject (bottom 98%)", rows[0]["problems"])
        self.assertFalse(rows[0]["ok"])
        self.assertGreater(len([x for x in rows if not x.get("kept")]), 1)                               # it was drawn again rather than built on

    def test_a_drawn_subject_that_came_back_as_a_scene_is_drawn_again_not_matted_away(self):
        """The rainbow: asked for a plain light grey background, the model drew a SKY (frame saturation 75.2 against 9.1 for the next highest). Matting that was the worst option measured -
        it kept 7% of the picture - and a redraw is the cure, which the asset loop already has."""
        job, _, _ = run_director([DRAWN_CHAR], [["pal"]], photo=False)
        run_pictures(job, inspect=scene_inspect)
        rows = [x for x in job.read("verify.json")["assets"] if x["kind"] == "drawn"]
        self.assertIn("the background is not plain", rows[0]["problems"])
        self.assertGreater(len([x for x in rows if not x.get("kept")]), 1)

    def test_a_photographed_crop_is_still_matted_because_there_the_background_is_a_real_room(self):
        """The change above must not touch the path it was never about: a crop out of the user's own photo carries a real background, which is the whole reason rembg is here."""
        job, _, _ = run_director([self.NO_ADD], [["hus"]])
        r = run_pictures(job)
        matted = job.dir / "assets" / "char_hus_matte.png"
        self.assertTrue(matted.is_file())
        self.assertEqual(dict(r["uploads"])[f"{job.id[:24]}_hus.png"], matted.read_bytes())
        self.assertEqual([p for p in r["edit"] if p.startswith("Picture 1 shows one subject")], [])      # and still never generatively redrawn

    def worker(self, out_png, answer, code=0):
        """subprocess.run, with ONLY the matte worker faked: filmset's ffmpeg calls go through to the real thing (the grey canvas and the size are what is being tested)."""
        real = subprocess.run

        def run(cmd, **kw):
            if "matte_worker.py" not in " ".join(map(str, cmd)): return real(cmd, **kw)
            if out_png: Path(cmd[-2]).write_bytes(out_png)
            return subprocess.CompletedProcess(cmd, code, answer, "")
        return run

    def test_the_matte_is_a_flat_grey_picture_of_the_cuts_own_size_so_nothing_downstream_meets_an_alpha_channel(self):
        cfg = dict(CFG, matte={"python": sys.executable, "model": "u2net"})
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "c.png"; src.write_bytes(png_bytes("white", 90, 260)); dst = Path(d) / "m.png"
            with mock.patch.object(filmset.subprocess, "run", side_effect=self.worker(png_bytes("blue", 90, 260), json.dumps({"secs": 0.1, "alpha": 0.25}))):
                self.assertGreaterEqual(filmset.matte(cfg, src, dst), 0.0)
            self.assertEqual(filmset.size_of(dst), (90, 260))                                            # the crop's own size: the one edit is sized from it
            pix = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=pix_fmt", "-of", "csv=p=0", str(dst)], capture_output=True, text=True).stdout.strip()
            self.assertEqual(pix, "rgb24")                                                               # flat on grey: no alpha for the upload, the check sheets or the edit model to surprise

    def test_a_worker_that_fails_or_finds_no_subject_raises_rather_than_handing_back_an_empty_asset(self):
        cfg = dict(CFG, matte={"python": sys.executable, "model": "u2net"})
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "c.png"; src.write_bytes(png_bytes("white", 90, 260))
            for out, answer, code in ((png_bytes("blue", 90, 260), json.dumps({"alpha": 0.0}), 0), (None, "", 1), (png_bytes("blue", 90, 260), "", 1)):
                with mock.patch.object(filmset.subprocess, "run", side_effect=self.worker(out, answer, code)):
                    self.assertRaises(filmset.MatteError, filmset.matte, cfg, src, Path(d) / "m.png")
            self.assertRaises(filmset.MatteError, filmset.matte, dict(CFG, matte={"python": "/no/such/python"}), src, Path(d) / "m.png")


class TheComposePrompt(unittest.TestCase):
    def test_it_names_each_slot_and_describes_none_of_them(self):
        p = filmset.compose_prompt(["the place", "Leo", "Mia"], ["Leo", "Mia"], "They shake hands", "close", "photographic realism")
        self.assertTrue(p.startswith("Picture 1 is the place. Picture 2 is Leo. Picture 3 is Mia."))
        self.assertIn("Put Leo and Mia into the place of Picture 1 - exactly 2 subject(s), nothing and nobody else.", p)
        self.assertIn("Keep the place of Picture 1 exactly as it is", p); self.assertIn("A close shot", p); self.assertIn("They shake hands", p); self.assertTrue(p.endswith("photographic realism"))
        self.assertIn("exactly 1 subject(s)", filmset.compose_prompt(["the place", "Leo"], ["Leo"], "a", "wide", ""))      # never "person": the subject may be a dog or a car

    def test_the_prompt_the_stage_posts_says_nothing_the_pictures_already_show(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]])
        r = run_pictures(job)
        key = [p for p in r["edit"] if p.startswith("Picture 1 is the place.")]
        self.assertEqual(len(key), 2)
        self.assertTrue(key[0].startswith("Picture 1 is the place. Picture 2 is Husband"))      # the subject slot also says what they are
        for word in ("race track", "grandstands", "asphalt", "chequered"):
            self.assertNotIn(word, key[0], word)                                                # the PLACE is only named: describing it overrode its plate
        self.assertIn("Husband, ", key[0])                                                      # the subject's own words follow their name (the old path kept "floppy ears" this way)
        self.assertIn(ACTION, key[0])

    def test_the_graph_connects_the_plate_first_and_the_characters_after_it(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]])
        r = run_pictures(job)
        g = next(g for g in r["graphs"] if any(str(n["inputs"].get("prompt", "")).startswith("Picture 1 is the place.") for n in g.values()))
        enc = next(n for n in g.values() if n["class_type"] == "TextEncodeQwenImageEditPlus" and n["inputs"]["prompt"])
        loaded = [g[enc["inputs"][f"image{i}"][0]]["inputs"]["image"] for i in (1, 2, 3)]
        self.assertTrue(loaded[0].endswith("_plate_track_medium.png")); self.assertTrue(loaded[1].endswith("_hus.png")); self.assertTrue(loaded[2].endswith("_pal.png"))
        self.assertNotIn("image4", enc["inputs"])
        self.assertEqual(enc["inputs"]["vae"], ["3", 0]); self.assertEqual(g["6"]["inputs"]["steps"], CFG["edit"]["steps"]); self.assertEqual(g["6"]["inputs"]["cfg"], CFG["edit"]["cfg"])
        self.assertEqual(g["9"]["inputs"]["lora_name"], CFG["edit"]["lora"]); self.assertEqual((g["5"]["inputs"]["width"], g["5"]["inputs"]["height"]), (1328, 744))

    def test_every_prompt_built_here_stays_far_under_the_3090s_ceiling_even_at_full_length(self):
        """Prompts of about 1,200 characters reset the shared box on 2026-11-17: the plate, the action and the look are each capped so no prompt built here can grow with the writer's mood."""
        an = {"places": [{"id": "p", "name": "n", "plate": "word " * 400}], "shot_list": [{"place": "p", "framing": "close"}],
              "characters": [{"id": "a", "stated_look": "gloved " * 200, "in": ["1.1"]}, {"id": "b", "stated_look": "", "in": []}]}
        filmset.norm_places(an, 1)
        spec = filmset.assets(an, {"cast": [{"id": "a", "name": "Aaa " * 20, "photo": True, "photos": [1]}, {"id": "b", "name": "Bbb " * 20, "appearance": "tall " * 100}]}, "painterly " * 100)
        film = filmset.shot_spec(an["shot_list"][0], ["a", "b"], "they walk " * 100)
        nms = [x["name"] for x in spec["characters"]]
        built = [filmset.PLATE_PROMPT.format(plate=an["places"][0]["plate"], style=spec["look"]),
                 filmset.CHAR_PROMPT.format(look=spec["characters"][1]["look"], name=nms[1], style=spec["look"]),
                 filmset.clean_prompt(spec["characters"][0]["add"]),
                 filmset.compose_prompt(["the place"] + nms, nms, film["action"], film["framing"], spec["look"]),
                 filmset.compose_prompt(nms, nms, film["action"], film["framing"], spec["look"], plate_words="a place " * 10)]      # the no-plate form, which names the place in words as well
        for p in built: self.assertLessEqual(len(filmset.with_policy(p, CLAUSE)), filmset.PROMPT_CEILING, f"{len(p)}: {p[:60]}")      # what is POSTED: the no-text clause is on the end of every one of them

    def test_a_shot_with_nobody_in_it_keeps_the_place_and_asks_for_no_one(self):
        p = filmset.compose_prompt(["the place"], [], "wind moves the grass", "wide", "anime")
        self.assertTrue(p.startswith("Picture 1 is the place.")); self.assertIn("no subject of any kind in it", p); self.assertNotIn("Put  into", p)


class TheCheck(unittest.TestCase):
    def test_a_frame_whose_character_is_not_their_reference_is_rejected_and_composed_again(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        r = run_pictures(job, checks=[bad_check(["Husband", "Pal"], "Husband"), good_check(["Husband", "Pal"])])
        key = [g for g in r["graphs"] if any(str(n["inputs"].get("prompt", "")).startswith("Picture 1 is the place.") for n in g.values())]
        self.assertEqual(len(key), 2)                                                           # the first candidate was thrown away
        self.assertNotEqual(key[0]["6"]["inputs"]["seed"], key[1]["6"]["inputs"]["seed"])        # a new seed, the same words
        rep = job.read("verify.json")["1"]
        self.assertEqual([x["ok"] for x in rep], [False, True]); self.assertIn("Husband does not match their reference", rep[0]["problems"])
        self.assertEqual((job.dir / "images" / "01.png").read_bytes(), png_bytes(COLORS[len(r["graphs"]) % len(COLORS)]))       # the picture kept is the one that passed

    def test_the_candidates_stop_at_the_first_clean_one(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        r = run_pictures(job, checks=[good_check(["Husband", "Pal"])])
        self.assertEqual(len([p for p in r["edit"] if p.startswith("Picture 1 is the place.")]), 1)
        self.assertEqual(job.read("verify.json")["1"], [{"attempt": 1, "ok": True, "problems": [], "check_secs": job.read("verify.json")["1"][0]["check_secs"]}])

    def test_when_none_is_clean_the_one_with_the_fewest_problems_is_kept_and_reported_last(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        two = json.dumps({"same": {"Husband": False, "Pal": False}, "strangers": 1, "place_ok": True, "cut_off": False})
        one = json.dumps({"same": {"Husband": True, "Pal": False}, "strangers": 0, "place_ok": True, "cut_off": False})
        r = run_pictures(job, checks=[two, one] + [two] * 8)
        rep = job.read("verify.json")["1"]
        key = [p for p in r["edit"] if p.startswith("Picture 1 is the place.")]
        self.assertEqual(len([p for p in key if ACTION in p]), CFG["edit"]["candidates"])         # the NORMAL candidates are unchanged in number...
        self.assertEqual(len([p for p in key if filmset.SIMPLE_ACTION in p]), 1)                  # ...and every one of them had an identity problem, so the shot got one simplified attempt as well
        self.assertEqual(rep[-1]["attempt"], 2); self.assertIs(rep[-1]["ok"], False); self.assertEqual(rep[-1]["problems"], ["Pal does not match their reference"])     # result.json reads the last row
        self.assertIs(rep[-1]["published_with_problems"], True)

    def test_the_question_puts_the_references_above_the_frame_and_asks_about_the_frame_only(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        r = run_pictures(job)
        ask = next(a for a in r["asked"] if "reference subject picture" in a)
        self.assertIn("The top strip of this image shows 2 reference subject picture(s), left to right: Husband, Pal.", ask)
        self.assertIn("Answer about the frame below only", ask); self.assertIn('"Husband": true or false', ask); self.assertIn("the setting of the frame is the race track", ask)
        self.assertIn("the same kind of creature or object", ask)                                       # a reference may be a car: "the same creature" asked about nothing a car has
        self.assertIn("people, animals, or anything of the same kind as a reference", ask)              # a stranger is any SUBJECT that is not a reference...
        self.assertIn("what belongs to the place itself", ask)                                          # ...but the plate's own cars and benches are not strangers, or every candidate fails
        self.assertIn("the top of a subject is cut off by the top edge", ask)                           # never "a head": the subject may be a dog or a product

    def test_a_checker_that_cannot_run_never_throws_a_picture_away(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(llm, "ask_about_image", side_effect=llm.LLMError("down")):
                self.assertEqual(filmset.check_frame(CFG, [], ["A"], "a street", png_bytes(), Path(d) / "c.png"), [])
            with mock.patch.object(llm, "ask_about_image", return_value="not json"):
                self.assertEqual(filmset.check_frame(CFG, [], ["A"], "a street", png_bytes(), Path(d) / "c.png"), [])

    def test_one_reference_is_stacked_as_well_as_two(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d); a = d / "a.png"; a.write_bytes(png_bytes("red", 100, 200))
            for refs in ([], [a], [a, a]):
                out = filmset.check_sheet(refs, png_bytes("blue", 160, 120), d / "sheet.png")
                self.assertTrue(out.is_file() and out.stat().st_size > 0, refs); out.unlink()


class ThePlateFollowsTheFraming(unittest.TestCase):
    def test_a_close_shot_sees_less_of_the_plate_than_a_wide_one_and_each_is_made_once(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus"], ["hus"], ["hus"]], framings=["close", "wide", "close"])
        r = run_pictures(job)
        plates = [n for n, _ in r["uploads"] if "_plate_track_" in n]
        self.assertEqual(sorted(plates), sorted({p for p in plates}))                           # one upload per (place, framing), not per shot
        self.assertEqual(len(plates), 2)
        self.assertTrue((job.dir / "assets" / "plate_track_close.png").is_file())
        self.assertEqual(filmset.size_of(job.dir / "assets" / "plate_track_close.png"), filmset.size_of(job.dir / "assets" / "plate_track.png"))      # cropped in, scaled back out

    def test_every_shot_lands_where_the_rest_of_the_pipeline_expects_its_picture(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus"], ["hus"]])
        run_pictures(job)
        self.assertEqual(sorted(p.name for p in (job.dir / "images").iterdir()), ["01.png", "02.png"])


class EveryPromptCarriesTheNoTextClause(unittest.TestCase):
    """[policy] image_text is appended to every prompt of the old path (measured 2026-11-16: without it the picture model writes garbled or Chinese signage onto signs, shirts and dashboards).
    The asset path posted four kinds of prompt and none of them carried it."""
    def test_the_plate_the_drawn_character_the_clean_edit_and_the_compose_prompt_all_carry_it(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        r = run_pictures(job)
        for p in r["t2i"] + r["edit"]:
            self.assertTrue(p.endswith(", " + CLAUSE), p[-60:]); self.assertNotIn("., " + CLAUSE, p)      # the old path strips the trailing "." first, and so does this one
        self.assertEqual(len([p for p in r["t2i"] if "Pal" in p]), 1)                         # the drawn character...
        self.assertEqual(len([p for p in r["t2i"] if "grandstands" in p]), 1)                 # ...the plate...
        self.assertEqual(len([p for p in r["edit"] if p.startswith("Picture 1 shows one subject.")]), 1)      # ...the one clean edit...
        self.assertEqual(len([p for p in r["edit"] if p.startswith("Picture 1 is the place.")]), 1)           # ...and the compose prompt

    def test_an_empty_clause_leaves_the_prompts_exactly_as_they_were(self):
        off = copy.deepcopy(CFG); off["policy"] = dict(off["policy"], image_text="")
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]], cfg=off)
        r = run_pictures(job, cfg=off)
        for p in r["t2i"] + r["edit"]: self.assertFalse(p.endswith(",") or p.endswith(", "), p[-40:])
        self.assertTrue(next(p for p in r["t2i"] if "Pal" in p).endswith("anime"))
        self.assertEqual(filmset.with_policy("a prompt", ""), "a prompt")


class NoPromptAssumesTheSubjectIsAPerson(unittest.TestCase):
    """Everything is a SUBJECT: a person, a dog, a car, a product. Human anatomy in a prompt is how a dog was framed "from the chest up" and a car was asked to keep its head in frame."""
    BODY = ("from about the knees up", "from the chest up", "their faces clearly visible", "Everyone's head", "full body, standing", "no people and no animals anywhere", "a head is cut off")

    def test_no_prompt_the_stage_posts_talks_about_a_body(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]], framings=["medium", "close"])
        r = run_pictures(job)
        for p in r["t2i"] + r["edit"] + r["asked"]:
            for w in self.BODY: self.assertNotIn(w, p, w)

    def test_each_framing_still_says_how_much_of_the_subject_is_seen(self):
        self.assertIn("broad view of the place", filmset.FRAMING_WORDS["wide"])
        self.assertIn("upper two thirds of each subject", filmset.FRAMING_WORDS["medium"])
        self.assertIn("details clearly visible", filmset.FRAMING_WORDS["close"])              # a close shot is still the shot that shows detail
        p = filmset.compose_prompt(["the place", "Leo"], ["Leo"], "a", "close", "")
        self.assertIn("The top of every subject is fully inside the frame.", p)


class WhenAnAssetCannotBeDrawn(unittest.TestCase):
    """One failed render must not cost the whole video: the clean edit was wrapped, the character draw and the plate draw were not, so a single ComfyUI hiccup killed every shot that came after."""
    def test_a_character_that_cannot_be_drawn_is_left_out_of_their_shots_and_the_video_is_finished(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]])
        r = run_pictures(job, fail=lambda p: "Pal" in p and "Picture" not in p)
        self.assertEqual(sorted(p.name for p in (job.dir / "images").iterdir()), ["01.png", "02.png"])
        key = [p for p in r["edit"] if p.startswith("Picture 1 is the place.")]
        self.assertEqual(len(key), 2); self.assertNotIn("Pal", key[0])                        # composed from the plate and Husband alone
        self.assertTrue(key[0].startswith("Picture 1 is the place. Picture 2 is Husband"))

    def test_a_plate_that_cannot_be_drawn_leaves_its_shots_naming_the_place_in_words(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        r = run_pictures(job, fail=lambda p: "grandstands" in p)
        self.assertTrue((job.dir / "images" / "01.png").is_file())
        key = next(p for p in r["edit"] if p.startswith("Picture 1 is Husband"))               # Picture 1 is a SUBJECT now: the labels must not still call it the place
        self.assertNotIn("the place of Picture 1", key); self.assertIn("the race track", key)
        self.assertIn("Picture 2 is Pal", key); self.assertNotIn("Picture 3", key)


class TheSlotsAndTheirLabels(unittest.TestCase):
    def test_they_are_built_from_one_list_so_a_missing_plate_cannot_shift_every_subject_a_slot(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        r = run_pictures(job, fail=lambda p: "grandstands" in p)
        g = next(g for g in r["graphs"] if prompt_of(g).startswith("Picture 1 is Husband"))
        enc = next(n for n in g.values() if n["class_type"] == "TextEncodeQwenImageEditPlus" and n["inputs"]["prompt"])
        self.assertTrue(g[enc["inputs"]["image1"][0]]["inputs"]["image"].endswith("_hus.png"))      # the picture in slot 1 is the one the prompt calls slot 1
        self.assertTrue(g[enc["inputs"]["image2"][0]]["inputs"]["image"].endswith("_pal.png"))
        self.assertNotIn("image3", enc["inputs"])

    def test_the_place_in_words_only_appears_when_its_plate_is_gone(self):
        with_plate = filmset.compose_prompt(["the place", "Leo"], ["Leo"], "a", "wide", "")
        self.assertIn("Keep the place of Picture 1 exactly as it is", with_plate); self.assertNotIn("The place is", with_plate)
        no_plate = filmset.compose_prompt(["Leo"], ["Leo"], "a", "wide", "", plate_words="a race track")
        self.assertTrue(no_plate.startswith("Picture 1 is Leo.")); self.assertIn("Put Leo into a race track", no_plate)
        self.assertIn("The place is a race track:", no_plate); self.assertNotIn("Picture 1 exactly as it is", no_plate)


class TheBestCandidate(unittest.TestCase):
    """The count of problems ranked "the wrong dog" level with "something is cut off": a frame whose subject is not its reference is unusable however it is framed."""
    def test_an_identity_problem_outranks_any_number_of_framing_nits(self):
        self.assertLess(filmset.cost([filmset.PLACE_BAD, filmset.CUT_OFF]), filmset.cost([filmset.MISMATCH.format(name="Leo")]))
        self.assertLess(filmset.cost([filmset.CUT_OFF]), filmset.cost([filmset.STRANGERS.format(n=1)]))
        self.assertLess(filmset.cost([filmset.MISMATCH.format(name="Leo")]), filmset.cost([filmset.MISMATCH.format(name="Leo"), filmset.CUT_OFF]))
        self.assertEqual(filmset.cost([]), (0, 0))

    def test_the_kept_frame_is_the_one_with_no_identity_problem_even_though_it_has_more_problems(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        one_wrong = json.dumps({"same": {"Husband": False, "Pal": True}, "strangers": 0, "place_ok": True, "cut_off": False})
        two_nits = json.dumps({"same": {"Husband": True, "Pal": True}, "strangers": 0, "place_ok": False, "cut_off": True})
        run_pictures(job, checks=[one_wrong, two_nits])
        rep = job.read("verify.json")["1"]
        self.assertEqual(rep[-1]["attempt"], 2); self.assertEqual(rep[-1]["problems"], [filmset.CUT_OFF]); self.assertEqual(rep[-1]["notes"], [filmset.PLACE_BAD])      # the nit is kept over the identity problem; the place verdict is a NOTE, not a problem
        self.assertEqual(rep[0]["problems"], ["Husband does not match their reference"])

    def test_a_place_mismatch_alone_is_advisory_it_is_noted_in_the_log_and_never_retried(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        only_place = json.dumps({"same": {"Husband": True, "Pal": True}, "strangers": 0, "place_ok": False, "cut_off": False})
        run_pictures(job, checks=[only_place])
        rep = job.read("verify.json")["1"]
        self.assertEqual(len(rep), 1); self.assertTrue(rep[0]["ok"]); self.assertEqual(rep[0]["problems"], []); self.assertEqual(rep[0]["notes"], [filmset.PLACE_BAD])
        self.assertIn("the place check says the frame does not match its plate (advisory", (job.dir / "log.txt").read_text())

    def test_every_candidate_keeps_its_own_check_sheet_instead_of_overwriting_the_last(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        bad = json.dumps({"same": {"Husband": False, "Pal": True}, "strangers": 0, "place_ok": True, "cut_off": False})
        run_pictures(job, checks=[bad])
        sheets = sorted(p.name for p in (job.dir / "assets").iterdir() if p.name.startswith("check"))
        self.assertEqual(sheets, [f"check01_{k}.png" for k in range(1, CFG["edit"]["candidates"] + 1)] + ["check01_simple.png"])      # the evidence for every rejected frame, not just the last, the simplified attempt included


class AnAssetIsCheckedBeforeAnythingIsBuiltOnIt(unittest.TestCase):
    """A drawn character was used unchecked: one weak draw (a character without the robes and glasses its own description named) was the reference all seven shots of a run were composed on.
    A DRAWN asset is now verified against the words the director wrote for it and drawn again if it fails; a CROPPED one is never redrawn (a redraw invents a different face), but its one clean edit is."""
    def test_a_drawn_asset_that_does_not_match_its_words_is_drawn_again_and_the_clean_draw_is_kept(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        r = run_pictures(job, assets=[asset_check(matches=False), asset_check()])
        pal = [p for p in r["t2i"] if "Pal" in p]
        self.assertEqual(len(pal), 2); self.assertEqual(pal[0], pal[1])                           # the same words, drawn again
        g = [g for g in r["graphs"] if any("Pal" in str(n["inputs"].get("prompt", "")) for n in g.values())]
        self.assertNotEqual(g[0]["6"]["inputs"]["seed"], g[1]["6"]["inputs"]["seed"])              # a new seed, like a keyframe candidate
        rows = [x for x in job.read("verify.json")["assets"] if x["kind"] == "drawn"]
        self.assertEqual([x["ok"] for x in rows], [False, True, True]); self.assertTrue(rows[-1]["kept"])
        self.assertEqual(rows[0]["problems"], ["Pal does not match their reference"])

    def test_a_drawn_asset_no_draw_passes_is_still_used_and_the_log_says_what_is_wrong_with_it(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        r = run_pictures(job, assets=[asset_check(how_many=2)])
        self.assertEqual(len([p for p in r["t2i"] if "Pal" in p]), CFG["edit"]["asset_candidates"])
        self.assertTrue((job.dir / "assets" / "char_pal.png").is_file())                           # a shot composed without its character is worse than one composed on the best draw
        rows = [x for x in job.read("verify.json")["assets"] if x["kind"] == "drawn"]
        self.assertEqual(rows[-1]["problems"], ["1 stranger(s) in the frame"]); self.assertIs(rows[-1]["ok"], False)
        self.assertIn("kept draw 1 of 3", (job.dir / "log.txt").read_text())

    def test_a_photographed_asset_is_never_redrawn_but_its_one_clean_edit_is_checked_and_done_again(self):
        job, _, _ = run_director([PHOTO_CHAR], [["hus"]])
        r = run_pictures(job, assets=[asset_check(plain=False), asset_check()])
        self.assertEqual(len([p for p in r["edit"] if p.startswith("Picture 1 shows one subject.")]), 2)
        self.assertFalse(any("Husband" in p for p in r["t2i"]), r["t2i"])                          # not one redraw of the photographed subject
        rows = [x for x in job.read("verify.json")["assets"] if x["kind"] == "clean"]
        self.assertEqual([x["ok"] for x in rows], [False, True, True]); self.assertEqual(rows[0]["problems"], [filmset.ASSET_BG])

    def test_the_look_is_asked_only_of_a_drawn_asset_because_a_crop_is_exact(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        r = run_pictures(job)
        asks = [a for a in r["asked"] if "This single picture" in a]
        self.assertEqual(len(asks), 2)                                                             # the drawn character and the one clean edit of the crop
        drawn = next(a for a in asks if "matches" in a); crop = next(a for a in asks if "matches" not in a)
        self.assertIn("red overalls", drawn); self.assertIn("how_many", crop); self.assertIn("plain", crop)
        for a in asks: self.assertIn("a person, an animal, a vehicle, an object", a)               # everything is a subject: the question may never assume a person

    def test_the_asset_verdict_is_ranked_the_way_a_keyframes_is_and_a_checker_that_cannot_run_keeps_the_picture(self):
        png = png_bytes()
        with mock.patch.object(llm, "ask_about_image", return_value=asset_check(how_many=2, plain=False)):
            self.assertEqual(filmset.check_asset(CFG, png, "Leo", "a dog"), ["1 stranger(s) in the frame", filmset.ASSET_BG])
        with mock.patch.object(llm, "ask_about_image", return_value=asset_check(how_many=0)):
            self.assertEqual(filmset.check_asset(CFG, png, "Leo", "a dog"), ["Leo does not match their reference"])      # nothing there to be the subject
        with mock.patch.object(llm, "ask_about_image", return_value=asset_check(matches=False)):
            self.assertEqual(filmset.check_asset(CFG, png, "Leo"), [])                              # no words passed (a crop): the look is never asked about
            self.assertGreater(filmset.cost(filmset.check_asset(CFG, png, "Leo", "a dog")), filmset.cost([filmset.ASSET_BG]))      # not the subject outranks a busy background
        for answer in ("not json", json.dumps({"how_many": "two"})):
            with mock.patch.object(llm, "ask_about_image", return_value=answer): self.assertEqual(filmset.check_asset(CFG, png, "Leo", "a dog"), [])
        with mock.patch.object(llm, "ask_about_image", side_effect=llm.LLMError("down")):
            self.assertEqual(filmset.check_asset(CFG, png, "Leo", "a dog"), [])


class NothingShipsSilentlyWithAnIdentityProblem(unittest.TestCase):
    """Shot 1 of a real run failed its check on all 6 candidates ("1 stranger(s) in the frame; Leo does not match their reference") and was published without a word.
    Every candidate having a SERIOUS problem now buys one last attempt with the shot simplified, and whatever goes out says what is wrong with it."""
    BAD = json.dumps({"same": {"Husband": False, "Pal": True}, "strangers": 1, "place_ok": True, "cut_off": False})

    def test_the_last_attempt_drops_to_the_first_subject_of_the_shot_with_a_plain_action(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        r = run_pictures(job, checks=[self.BAD] * CFG["edit"]["candidates"] + [good_check(["Husband"])])
        simple = next(p for p in r["edit"] if filmset.SIMPLE_ACTION in p)
        self.assertNotIn("Pal", simple); self.assertIn("exactly 1 subject(s)", simple); self.assertNotIn(ACTION, simple)
        g = next(g for g in r["graphs"] if filmset.SIMPLE_ACTION in prompt_of(g))
        enc = next(n for n in g.values() if n["class_type"] == "TextEncodeQwenImageEditPlus" and n["inputs"]["prompt"])
        self.assertTrue(g[enc["inputs"]["image1"][0]]["inputs"]["image"].endswith("_plate_track_medium.png"))
        self.assertTrue(g[enc["inputs"]["image2"][0]]["inputs"]["image"].endswith("_hus.png")); self.assertNotIn("image3", enc["inputs"])
        rep = job.read("verify.json")["1"]
        self.assertIs(rep[-1]["simplified"], True); self.assertIs(rep[-1]["ok"], True); self.assertTrue(rep[-1]["kept"]); self.assertNotIn("published_with_problems", rep[-1])
        self.assertEqual((job.dir / "images" / "01.png").read_bytes(), png_bytes(COLORS[len(r["graphs"]) % len(COLORS)]))      # the kept picture is the simplified one

    def test_a_simplified_attempt_that_is_no_better_publishes_the_best_candidate_and_says_so(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        run_pictures(job, checks=[self.BAD])
        rep = job.read("verify.json")["1"]
        self.assertIs(rep[-2]["simplified"], True); self.assertIs(rep[-2]["ok"], False)
        self.assertTrue(rep[-1]["kept"]); self.assertIs(rep[-1]["published_with_problems"], True)      # visible afterwards, not only in the log
        self.assertEqual(rep[-1]["problems"], ["1 stranger(s) in the frame", "Husband does not match their reference"])
        log = (job.dir / "log.txt").read_text()
        self.assertIn("PUBLISHED WITH PROBLEMS", log); self.assertIn("every candidate had an identity problem", log)

    def test_a_framing_nit_is_not_worth_a_render_so_the_shot_is_not_simplified(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        nits = json.dumps({"same": {"Husband": True, "Pal": True}, "strangers": 0, "place_ok": False, "cut_off": True})
        r = run_pictures(job, checks=[nits])
        self.assertEqual(len([p for p in r["edit"] if filmset.SIMPLE_ACTION in p]), 0)
        rep = job.read("verify.json")["1"]
        self.assertEqual(len(rep), CFG["edit"]["candidates"] + 1); self.assertIs(rep[-1]["published_with_problems"], True)      # kept as before, but no longer silently

    def test_the_log_counts_the_candidates_that_were_really_rendered(self):
        """The row repeated for the kept picture was counted as a candidate: the shot that went out wrong on 2026-11-28 had 5 candidates and 5 check sheets but logged "from 6 candidate(s)"."""
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        run_pictures(job, checks=[self.BAD])
        sheets = len([p for p in (job.dir / "assets").iterdir() if p.name.startswith("check01_") and "simple" not in p.name])
        self.assertIn(f"from {sheets} candidate(s) + 1 simplified", (job.dir / "log.txt").read_text())
        job2, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        run_pictures(job2, checks=[good_check(["Husband", "Pal"])])
        self.assertIn("from 1 candidate(s): clean", (job2.dir / "log.txt").read_text())

    def test_the_counts_the_job_logs_at_the_end_tell_the_three_apart(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus", "pal"], ["hus", "pal"]])
        clean = good_check(["Husband", "Pal"])
        run_pictures(job, checks=[clean] + [self.BAD] * CFG["edit"]["candidates"] + [good_check(["Husband"])] + [self.BAD])      # shot 1 clean, shot 2 simplified, shot 3 published with problems
        self.assertIn("3 keyframe(s): 1 clean, 1 simplified, 1 published with problems", (job.dir / "log.txt").read_text())

    def test_no_prompt_of_a_simplified_shot_assumes_the_subject_is_a_person(self):
        for w in NoPromptAssumesTheSubjectIsAPerson.BODY: self.assertNotIn(w, filmset.SIMPLE_ACTION, w)
        self.assertNotIn("stands", filmset.SIMPLE_ACTION); self.assertNotIn("face", filmset.SIMPLE_ACTION)


class CropBoxes(unittest.TestCase):
    """The vision model is asked for 0..1000. It has answered 0..1 (a silent 32x32 asset), swapped the corners and run past 1000 (an uncaught ffmpeg error that killed the job)."""
    def photo(self, d): p = Path(d) / "p.png"; p.write_bytes(png_bytes("white", 200, 300)); return p

    def test_a_box_is_ordered_and_clamped_and_an_unusable_one_falls_back_to_the_whole_photo(self):
        self.assertEqual(filmset.box_01([100, 100, 500, 900]), (0.1, 0.1, 0.5, 0.9))
        self.assertEqual(filmset.box_01([500, 900, 100, 100]), (0.1, 0.1, 0.5, 0.9))          # corners swapped
        self.assertEqual(filmset.box_01([-200, 100, 4000, 900]), (0.0, 0.1, 1.0, 0.9))        # out of range
        for bad in ([0.1, 0.1, 0.5, 0.9], [0, 0, 0, 0], [10, 10, 12, 12], "x", [1, 2, 3], [1, 2, 3, "a"]):
            self.assertIsNone(filmset.box_01(bad), bad)                                       # 0..1, empty, far too small, or not a box at all

    def test_an_unusable_box_crops_nothing_rather_than_a_32_px_sliver_and_says_so(self):
        with tempfile.TemporaryDirectory() as d:
            said = []; src = self.photo(d)
            self.assertEqual(filmset.crop(src, Path(d) / "a.png", [0.1, 0.1, 0.5, 0.9], log=said.append), [200, 300])
            self.assertTrue(any("not a usable crop" in m for m in said), said)
            self.assertEqual(filmset.crop(src, Path(d) / "b.png", [500, 900, 100, 100]), filmset.crop(src, Path(d) / "c.png", [100, 100, 500, 900]))
            self.assertEqual(filmset.crop(src, Path(d) / "e.png", [900, 0, 1100, 1000]), [32, 300])      # a box running past the photo is pushed back inside it (ffmpeg fails the job otherwise)
            self.assertEqual(filmset.size_of(Path(d) / "e.png"), (32, 300))

    def test_the_boxes_are_ordered_by_their_left_edge_whichever_corner_the_model_put_first(self):
        with tempfile.TemporaryDirectory() as d:
            rev = json.dumps({"boxes": [{"name": "x", "box": [1000, 1000, 300, 0]}, {"name": "y", "box": [200, 0, 0, 1000]}]})
            with mock.patch.object(llm, "ask_about_image", return_value=rev):
                got = filmset._boxes(CFG, self.photo(d), ["x", "y"], lambda m: None)
            self.assertEqual([b["name"] for b in got], ["y", "x"])                            # sorted by the right edge, the wrong subject landed on the wrong character
            self.assertEqual(len(got), 2)                                                     # never dropped: index 2 would shift onto its neighbour's box


class OneSubjectPerBox(unittest.TestCase):
    """The box IS what the matting model is given, and everything inside a crop is foreground to it: the first real matte of a photo was messy only because the one box held BOTH people."""
    def test_the_question_asks_for_one_tight_box_per_subject_and_still_assumes_no_person(self):
        q = filmset.BOXES_ASK.format(names="Leo")
        self.assertTrue(q.startswith("Locate every subject"))                                 # a photo of a dog has no PERSON to find
        self.assertIn("EXACTLY ONE box per subject", q); self.assertIn("must not contain any part of a neighbouring subject", q)
        for w in NoPromptAssumesTheSubjectIsAPerson.BODY: self.assertNotIn(w, q, w)

    def test_two_overlapping_boxes_are_split_at_the_middle_so_neither_holds_the_other_subject(self):
        self.assertEqual(filmset.separate([[0, 0, 600, 1000], [400, 0, 1000, 1000]]), [[0, 0, 500, 1000], [500, 0, 1000, 1000]])
        self.assertEqual(filmset.separate([[0, 0, 1000, 600], [0, 400, 1000, 1000]]), [[0, 0, 1000, 500], [0, 500, 1000, 1000]])      # the axis they overlap least, whichever it is
        self.assertEqual(filmset.separate([[0, 0, 400, 1000], [600, 0, 1000, 1000]]), [[0, 0, 400, 1000], [600, 0, 1000, 1000]])      # already apart: untouched
        self.assertEqual(filmset.separate([[600, 0, 1000, 1000], [0, 0, 700, 1000]]), [[600, 0, 1000, 1000], [0, 0, 600, 1000]])      # right box first: order is the subject it belongs to, never re-sorted

    def test_an_uneven_overlap_leaves_the_larger_share_to_the_box_it_lies_nearer_to(self):
        a, b = filmset.separate([[0, 0, 600, 1000], [500, 0, 700, 1000]])
        self.assertEqual((a[2], b[0]), (500, 500))                                            # the small box sits almost entirely in the overlap: it keeps all of it, the big one steps out
        self.assertGreater((b[2] - b[0]) / 200.0, 0.9)

    def test_a_box_that_swallowed_its_neighbour_is_cut_back_to_them_when_that_costs_it_little(self):
        """The measured failure: one box held BOTH subjects, so the matte came out with two in it. That box reaches past its neighbour on ONE side only, and here
        trimming it to their edge costs it 15% of itself - a small subject standing at one end of a big one (a person beside a car)."""
        said = []
        self.assertEqual(filmset.separate([[0, 0, 1000, 800], [850, 200, 1000, 900]], said.append), [[0, 0, 850, 800], [850, 200, 1000, 900]])
        self.assertEqual(said, [])                                                            # a cut was possible, so nothing is left for the matting model to find two subjects in

    def test_a_cut_that_would_take_most_of_the_wider_subject_is_refused_and_the_pair_is_cropped_whole(self):
        """MEASURED 2026-11-28, the owner's own photo: two people leaning together. Cutting his box back to hers took 45% of it - and his HEAD with it, because he leaned
        toward her - so his asset had no face and all seven shots invented one. A pair no rectangle can part is cropped WHOLE and shared by both of them."""
        said = []
        self.assertEqual(filmset.separate([[100, 0, 850, 1000], [500, 0, 900, 1000]], said.append), [[100, 0, 850, 1000], [500, 0, 900, 1000]])
        self.assertEqual(filmset.separate([[500, 0, 900, 1000], [100, 0, 850, 1000]]), [[500, 0, 900, 1000], [100, 0, 850, 1000]])      # whichever way round they come
        self.assertTrue(any("cannot be parted by a rectangle" in m for m in said), said)
        self.assertEqual(filmset.overlap_groups([[100, 0, 850, 1000], [500, 0, 900, 1000]]), [[0, 1]])      # what is left overlapping is ONE group: one crop, one asset
        self.assertEqual(filmset.union([[100, 0, 850, 1000], [500, 0, 900, 1000]]), [100, 0, 900, 1000])

    def test_boxes_that_were_parted_are_each_their_own_group(self):
        self.assertEqual(filmset.overlap_groups(filmset.separate([[0, 0, 600, 1000], [400, 0, 1000, 1000]])), [[0], [1]])

    def test_one_box_inside_another_is_left_alone_because_splitting_it_would_cut_a_subject_in_half(self):
        said = []
        self.assertEqual(filmset.separate([[0, 0, 1000, 1000], [400, 400, 600, 600]], said.append), [[0, 0, 1000, 1000], [400, 400, 600, 600]])
        self.assertTrue(any("inside one another" in m for m in said), said)                   # a dog in front of a person: flagged in the log, not butchered
        self.assertEqual(filmset.separate([[0, 0, 1000, 1000], [10, 0, 990, 1000]]), [[0, 0, 1000, 1000], [10, 0, 990, 1000]])      # the same subject found twice: cutting either one would cut it in half

    def test_the_stage_separates_the_boxes_it_gets_and_logs_them_before_and_after(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "p.png"; p.write_bytes(png_bytes("white", 200, 300)); said = []
            over = json.dumps({"boxes": [{"name": "x", "box": [0, 0, 600, 1000]}, {"name": "y", "box": [400, 0, 1000, 1000]}]})
            with mock.patch.object(llm, "ask_about_image", return_value=over):
                got = filmset._boxes(CFG, p, ["x", "y"], said.append)
            self.assertEqual([b["box"] for b in got], [[0, 0, 500, 1000], [500, 0, 1000, 1000]])
            self.assertEqual([b["name"] for b in got], ["x", "y"])                            # nothing dropped and nothing reordered: a box's place is the subject it belongs to
            self.assertIn("[[0, 0, 600, 1000], [400, 0, 1000, 1000]] -> [[0, 0, 500, 1000], [500, 0, 1000, 1000]]", " ".join(said))

    def test_the_pad_stops_half_way_to_the_next_subject_instead_of_putting_it_back_in(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "p.png"; src.write_bytes(png_bytes("white", 200, 300))
            self.assertEqual(filmset.crop(src, Path(d) / "a.png", [0, 0, 500, 1000]), [106, 300])                                     # alone: the full 6%, so no ear or bumper is shaved off
            self.assertEqual(filmset.crop(src, Path(d) / "b.png", [0, 0, 500, 1000], others=[[500, 0, 1000, 1000]]), [100, 300])      # touching its neighbour: nothing on that side
            self.assertEqual(filmset.crop(src, Path(d) / "c.png", [0, 0, 500, 1000], others=[[0, 0, 1000, 1000]]), [106, 300])        # an overlapping box is not a gap: the pad is unchanged


class SizesAndPlates(unittest.TestCase):
    def test_a_picture_keeps_its_own_aspect_at_about_a_megapixel_and_never_an_unrendered_shape(self):
        px = CFG["edit"]["width"] * CFG["edit"]["height"]
        for w, h in ((89, 268), (200, 300), (1000, 1000), (16, 9)):
            gw, gh = filmset.fit_size(w, h, px)
            self.assertAlmostEqual(gw * gh / px, 1.0, delta=0.03, msg=(w, h)); self.assertEqual((gw % 8, gh % 8), (0, 0))
            self.assertLessEqual(max(gw / gh, gh / gw), filmset.MAX_RATIO + 0.05, (w, h))
        self.assertLessEqual(max(filmset.fit_size(42, 300, px)), 8 * round(filmset.MAX_RATIO * (px / filmset.MAX_RATIO) ** 0.5 / 8) + 8)      # a 1:7 sliver is squeezed back to the shapes the box has drawn

    def test_only_the_places_the_shots_that_are_really_made_use_get_a_plate(self):
        an = {"places": [{"id": "a", "name": "A", "plate": PLATE}, {"id": "b", "name": "B", "plate": PLATE}],
              "shot_list": [{"place": "a"}, {"place": "b"}], "characters": []}
        spec = filmset.assets(an, {"cast": []}, "anime", n=1)
        self.assertEqual([p["id"] for p in spec["places"]], ["a"])                            # the second shot is never made: its plate was a render for nothing
        self.assertEqual([p["id"] for p in filmset.assets(an, {"cast": []}, "anime")["places"]], ["a", "b"])


class SourcesAndFingerprint(unittest.TestCase):
    def test_both_sources_carry_the_asset_plan_and_the_streamed_items_match_the_written_ones(self):
        job, it, msgs = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]])
        self.assertEqual(pipeline.ListSource(job).assets, it["assets"])
        streamed = [m[1] for m in msgs if m[0] == "shot"]
        self.assertEqual([x["film"] for x in streamed], [x["film"] for x in it["items"]])
        s = pipeline.FeedSource(); s.put(("assets", it["assets"])); s.put(("style", "ST")); s.put(("shot", streamed[0])); self.assertTrue(s.first())
        self.assertEqual(s.assets, it["assets"]); self.assertIsNone(pipeline.FeedSource().assets)

    def test_the_edit_model_and_the_keyframe_size_are_part_of_what_makes_the_pictures_re_run(self):
        req = {"video": True, "aspect": "16:9"}; items = [{"topic": "t"}]
        a = pipeline._images_inputs({}, CFG, req, items, "S", CAPS)
        self.assertEqual(a["edit"], CFG["edit"]); self.assertEqual(tuple(a["keyframe_size"]), (1328, 744))
        off = copy.deepcopy(CFG); off["director"] = dict(off["director"], assets=False)
        self.assertNotIn("edit", pipeline._images_inputs({}, off, req, items, "S", CAPS))


class Gate(unittest.TestCase):
    def wants(self, **over):
        c = copy.deepcopy(CFG)
        for sec, vals in over.items(): c[sec] = dict(c[sec], **vals)
        return c

    def test_it_is_for_videos_on_the_3090_with_an_edit_model_and_nothing_else(self):
        self.assertTrue(filmset.on(CFG, {"video": True}))
        self.assertFalse(filmset.on(CFG, {}))                                                    # a picture set keeps the old path
        self.assertFalse(filmset.on(self.wants(director={"assets": False}), {"video": True}))
        self.assertFalse(filmset.on(self.wants(edit={"unet": ""}), {"video": True}))             # no edit model configured: the old path, unchanged
        self.assertFalse(filmset.on(self.wants(image={"backend": "qwen-image-local"}), {"video": True}))
        self.assertFalse(filmset.on(self.wants(comfy={"backend": "z-image-turbo"}), {"video": True}))

    def test_the_keyframe_is_near_the_edit_models_own_size_whatever_the_aspect(self):
        self.assertEqual(filmset.keyframe_size(CFG, CAPS, {"aspect": "16:9"}), (1328, 744))      # the measured size
        self.assertEqual(filmset.keyframe_size(CFG, CAPS, {"aspect": "9:16"}), (744, 1328))
        self.assertEqual(filmset.keyframe_size(CFG, CAPS, {"aspect": "1:1"}), (992, 992))


class Defaults(unittest.TestCase):
    def test_the_shipped_config_has_the_asset_path_on_with_the_measured_edit_model(self):
        cfg, _ = config.load(); e = cfg["edit"]
        self.assertIs(cfg["director"]["assets"], True)
        self.assertEqual(e["unet"], "qwen_image_edit_2511_int8_convrot.safetensors"); self.assertEqual(e["clip"], "qwen_2.5_vl_7b_fp8_scaled.safetensors")
        self.assertEqual(e["vae"], "qwen_image_vae.safetensors"); self.assertIn("Lightning-4steps", e["lora"])
        self.assertEqual((e["steps"], e["cfg"], e["sampler"], e["scheduler"]), (4, 1.0, "euler", "simple"))
        self.assertEqual((e["width"], e["height"]), (1328, 744)); self.assertGreaterEqual(e["candidates"], 1)
        self.assertGreaterEqual(e["asset_candidates"], 1)                                     # draws of an asset that fails its own check; a crop is never redrawn, only its one clean edit is repeated

    def test_the_shipped_config_points_at_the_matting_venv(self):
        cfg, _ = config.load()
        self.assertTrue(cfg["matte"]["python"].endswith("/runtime/matte/bin/python"), cfg["matte"]["python"])
        self.assertEqual(cfg["matte"]["model"], "u2net")                                      # the model measured on 2026-11-28, cached under ~/.rembg so no job stops to download one


if __name__ == "__main__":
    unittest.main()


class ASubjectDrawnTwiceIsCaught(unittest.TestCase):
    """MEASURED 2026-11-28: "strangers" counts subjects that are NOT a reference, so a second Harry Potter standing beside the first is honestly zero strangers and the frame
    shipped as clean. A scan of 160 keyframes already on disk found 8 (5%) holding a duplicate, none of them ever reported."""

    def test_a_twinned_frame_is_rejected_and_the_next_candidate_is_kept(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        run_pictures(job, checks=[twin_check(["Husband", "Pal"]), good_check(["Husband", "Pal"])])
        rows = job.read("verify.json")["1"]
        self.assertEqual(rows[0]["problems"], ["the same subject appears more than once"])
        self.assertFalse(rows[0]["ok"])
        self.assertTrue(rows[-1]["ok"])                                                  # the clean candidate after it is what was kept

    def test_a_duplicate_outweighs_a_framing_nit_so_it_is_never_the_best_candidate(self):
        self.assertLess(filmset.cost([filmset.TWINNED]), filmset.cost([filmset.TWINNED, filmset.CUT_OFF]))
        self.assertGreater(filmset.cost([filmset.TWINNED]), filmset.cost([filmset.CUT_OFF, filmset.PLACE_BAD]))      # an identity failure beats any number of nits

    def test_the_question_names_no_kind_of_subject_so_it_holds_for_a_car_or_a_soap_bottle(self):
        ask = filmset.CHECK_ASK.format(n=1, names="Leo", place="a park", same='"Leo": true or false', ident='"Leo": true or false')
        self.assertIn("how many separate subjects are in the frame", ask)
        self.assertIn("the same subject appears MORE THAN ONCE", ask)
        for word in (" face", " hair", " clothing", " head", " person "):
            self.assertNotIn(word, ask.lower(), word)


class ADrawnAssetIsTightenedToItsSubject(unittest.TestCase):
    """A photographed asset is a tight crop of the subject (about half of it is subject: measured 51.4% and 52.3% on the owner's own photos). A drawn one was whatever the model framed,
    and since CHAR_PROMPT now asks for empty background above and below so that nothing is cut off, it is deliberately loose - Maya 31% subject, the jet 3.9%, the glasses 1.8%.
    The margin is a drawing aid, not something downstream needs, so it is cropped away and both paths hand the compose step the same kind of picture."""

    def test_the_margin_it_was_drawn_with_is_cropped_away(self):
        job, _, _ = run_director([DRAWN_CHAR], [["pal"]], photo=False)
        r = run_pictures(job)
        drawn, tight = job.dir / "assets" / "char_pal_draw.png", job.dir / "assets" / "char_pal.png"
        self.assertTrue(drawn.is_file() and tight.is_file())
        self.assertLess(filmset.size_of(tight)[0] * filmset.size_of(tight)[1],
                        filmset.size_of(drawn)[0] * filmset.size_of(drawn)[1])                   # strictly smaller: only background was removed
        self.assertEqual(dict(r["uploads"])[f"{job.id[:24]}_pal.png"], tight.read_bytes())       # and the TIGHT one is what every shot composes from
        self.assertIn("cropped to the subject", (job.dir / "log.txt").read_text())

    def test_the_cut_off_test_runs_before_the_tightening_not_after(self):
        """Afterwards the subject is MEANT to reach the edges, so measuring then would fail every asset. The order is: measure the picture as drawn, judge it, then tighten."""
        job, _, _ = run_director([DRAWN_CHAR], [["pal"]], photo=False)
        run_pictures(job)
        rows = [x for x in job.read("verify.json")["assets"] if x["kind"] == "drawn"]
        self.assertEqual(rows[-1]["problems"], [])                                               # the fixture's subject sits clear of the edges as drawn
        self.assertEqual(rows[-1]["edges"], {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0})

    def test_an_asset_with_a_problem_is_not_tightened_because_it_is_about_to_be_drawn_again(self):
        job, _, _ = run_director([DRAWN_CHAR], [["pal"]], photo=False)
        run_pictures(job, inspect=cut_inspect("bottom", 0.975))
        self.assertNotIn("cropped to the subject", (job.dir / "log.txt").read_text())


class AShotMustShowTheSubjectsItNames(unittest.TestCase):
    """MEASURED 2026-11-28, job 20261128-181602 clip 6 (the owner spotted it): the director wrote "a close-up shot focusing on the intertwined hands", the keyframe faithfully showed
    hands and waists with both heads out of frame, it passed every check, and Wan - having no face to hold on to - ended the clip on two completely different people.
    The old path had a test for this (verify.FACING_ASK) and the asset path dropped it, the same way it dropped the duplicate count."""

    def test_a_frame_that_hides_a_subject_is_rejected_even_though_nothing_else_is_wrong(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        run_pictures(job, checks=[hidden_check(["Husband", "Pal"], "Husband"), good_check(["Husband", "Pal"])])
        rows = job.read("verify.json")["1"]
        self.assertEqual(rows[0]["problems"], ["Husband is not shown well enough to be recognised"])
        self.assertFalse(rows[0]["ok"])
        self.assertTrue(rows[-1]["ok"])                                                  # the next candidate, which does show them, is kept

    def test_hiding_a_subject_outweighs_any_framing_nit(self):
        self.assertGreater(filmset.cost([filmset.NOT_SHOWN.format(name="Leo")]), filmset.cost([filmset.CUT_OFF, filmset.PLACE_BAD]))

    def test_the_writer_is_told_not_to_ask_for_a_shot_that_hides_them(self):
        self.assertIn("must SHOW each character it names well enough to recognise them", filmset.ACTION_RULE)
        self.assertIn("Never write a shot of only a detail of them", filmset.ACTION_RULE)

    def test_the_new_question_still_names_no_kind_of_subject(self):
        ask = filmset.CHECK_ASK.format(n=1, names="the X5", place="a street", same='"the X5": true or false', ident='"the X5": true or false')
        for word in (" face", " hair", " clothing", " head", " person ", " body", " hand"):
            self.assertNotIn(word, ask.lower(), word)


THIRD_CHAR = {"id": "nav", "name": "Nav", "origin": "invented", "role": "the navigator"}


def keyframes_of(r):
    """Only the COMPOSE graphs, in order: r["graphs"] also holds every asset draw and every plate."""
    return [g for g in r["graphs"] if " subject(s), nothing and nobody else" in prompt_of(g)]


class TwoSubjectsKeepTheSidesOfTheirFirstShotTogether(unittest.TestCase):
    """The edit model lays subjects out in Picture order, so the order the assets are CONNECTED in has a say in left and right.
    It used to be the director's own `who` list, which is speaker-first - a shot about the second subject names them first - so
    two anchors swapped sides from shot to shot of one video (measured 7 of 7 on job 20261128-211438: "both the news readers
    changed positions"). The words cannot fix it: that job's shot 3 said "sits on the right side" and she came out on the left.

    The order is now taken from the FIRST shot that composed the same set of subjects. The obvious key - the cast order - was
    tried first and MEASURED HARMFUL: on job 20261128-164736, whose director was already consistent, it flipped 2 shots of 4 and
    turned shot 7 into two Harry Potters. A video that is already consistent must be left alone, and this key leaves it alone."""
    BAD = json.dumps({"same": {"Husband": False, "Pal": False}, "strangers": 1, "place_ok": True, "cut_off": False})

    def test_a_later_shot_that_names_them_the_other_way_round_keeps_the_first_shots_order(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["pal", "hus"]])      # shot 2 is a shot ABOUT Pal, so the director names Pal first
        r = run_pictures(job, checks=[good_check(["Husband", "Pal"])] * 2)
        for g in keyframes_of(r):
            enc = next(n for n in g.values() if n["class_type"] == "TextEncodeQwenImageEditPlus" and n["inputs"]["prompt"])
            self.assertTrue(g[enc["inputs"]["image2"][0]]["inputs"]["image"].endswith("_hus.png"))
            self.assertTrue(g[enc["inputs"]["image3"][0]]["inputs"]["image"].endswith("_pal.png"))
        self.assertIn("Picture 2 is Husband", prompt_of(keyframes_of(r)[-1]))
        self.assertIn("Put Husband and Pal into", prompt_of(keyframes_of(r)[-1]))      # the sentence is read in the same order as the pictures
        self.assertIn("the order of their first shot together is kept", (job.dir / "log.txt").read_text())

    def test_the_first_shot_of_a_pair_sets_the_order_WHICHEVER_way_it_names_them(self):
        """The rule must not have a favourite. A video whose opening shot names Pal first keeps PAL first throughout -
        pinning to the cast instead reversed exactly this case and broke it."""
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["pal", "hus"], ["hus", "pal"]])
        r = run_pictures(job, checks=[good_check(["Husband", "Pal"])] * 2)
        for g in keyframes_of(r):
            enc = next(n for n in g.values() if n["class_type"] == "TextEncodeQwenImageEditPlus" and n["inputs"]["prompt"])
            self.assertTrue(g[enc["inputs"]["image2"][0]]["inputs"]["image"].endswith("_pal.png"))
            self.assertTrue(g[enc["inputs"]["image3"][0]]["inputs"]["image"].endswith("_hus.png"))

    def test_a_video_that_was_already_consistent_is_not_touched_at_all(self):
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["pal", "hus"], ["pal", "hus"], ["pal", "hus"]])
        r = run_pictures(job, checks=[good_check(["Husband", "Pal"])] * 3)
        for g in keyframes_of(r):
            enc = next(n for n in g.values() if n["class_type"] == "TextEncodeQwenImageEditPlus" and n["inputs"]["prompt"])
            self.assertTrue(g[enc["inputs"]["image2"][0]]["inputs"]["image"].endswith("_pal.png"))
        self.assertNotIn("the order of their first shot together is kept", (job.dir / "log.txt").read_text())

    def test_the_simplified_retry_still_keeps_the_subject_the_shot_is_ABOUT(self):
        """The trap. The last-resort retry keeps ONE asset and drops the rest, and that one must be chosen by the DIRECTOR's
        order, whose head is the subject the shot is about - never by the slot order, or a failed shot about the second-named
        subject would be republished showing only the first one."""
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["pal", "hus"]])      # shot 1 pins Husband first; shot 2 is ABOUT Pal and fails
        r = run_pictures(job, checks=[good_check(["Husband", "Pal"])] + [self.BAD] * CFG["edit"]["candidates"] + [good_check(["Pal"])])
        simple = next(p for p in r["edit"] if filmset.SIMPLE_ACTION in p)
        self.assertIn("Pal", simple); self.assertNotIn("Husband", simple); self.assertIn("exactly 1 subject(s)", simple)
        g = next(g for g in r["graphs"] if filmset.SIMPLE_ACTION in prompt_of(g))
        enc = next(n for n in g.values() if n["class_type"] == "TextEncodeQwenImageEditPlus" and n["inputs"]["prompt"])
        self.assertTrue(g[enc["inputs"]["image2"][0]]["inputs"]["image"].endswith("_pal.png")); self.assertNotIn("image3", enc["inputs"])

    def test_the_order_is_pinned_after_the_cut_so_a_crowded_shot_keeps_the_same_two_subjects(self):
        """MAX_IN_SHOT drops all but the first two the director named. Pinning BEFORE that cut would change WHICH two survive."""
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR, THIRD_CHAR], [["nav", "pal", "hus"]])
        r = run_pictures(job, checks=[good_check(["Nav", "Pal"])])
        g = keyframes_of(r)[-1]
        enc = next(n for n in g.values() if n["class_type"] == "TextEncodeQwenImageEditPlus" and n["inputs"]["prompt"])
        used = [g[enc["inputs"][s][0]]["inputs"]["image"] for s in ("image2", "image3")]
        self.assertTrue(used[0].endswith("_nav.png")); self.assertTrue(used[1].endswith("_pal.png"))      # the two the shot named, in the order it named them: this is their first shot together
        self.assertFalse(any(u.endswith("_hus.png") for u in used))      # Husband is first in the CAST and must not be pulled in by the ordering

    def test_a_different_set_of_subjects_is_pinned_separately(self):
        """Pal with Husband and Pal with Nav are two different pairs: one must not fix the other's order."""
        job, _, _ = run_director([PHOTO_CHAR, DRAWN_CHAR, THIRD_CHAR], [["pal", "hus"], ["nav", "pal"], ["hus", "pal"]])
        r = run_pictures(job, checks=[good_check(["Husband", "Pal"]), good_check(["Nav", "Pal"]), good_check(["Husband", "Pal"])])
        second = keyframes_of(r)[1]
        enc = next(n for n in second.values() if n["class_type"] == "TextEncodeQwenImageEditPlus" and n["inputs"]["prompt"])
        self.assertTrue(second[enc["inputs"]["image2"][0]]["inputs"]["image"].endswith("_nav.png"))      # its own first shot, not the Pal/Husband one
        third = keyframes_of(r)[2]
        enc = next(n for n in third.values() if n["class_type"] == "TextEncodeQwenImageEditPlus" and n["inputs"]["prompt"])
        self.assertTrue(third[enc["inputs"]["image2"][0]]["inputs"]["image"].endswith("_pal.png"))       # back to the Pal/Husband order set by shot 1
