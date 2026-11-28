"""The asset path ([director] assets, img_video/filmset.py): every character and every place is made ONCE, and each shot's picture is composed from those pictures by Qwen-Image-Edit.
What must hold, and what each one cost when it did not (measured 2026-11-27): a photographed character is CROPPED out of their photo, never redrawn (a redraw invented a different face);
what the request adds to that person is put on their asset by its one edit, so every shot inherits it; the compose prompt NAMES each picture slot and never describes what it already shows
(describing Picture 1 overrode the plate); and a frame whose character is not the same creature as its reference is rejected and composed again.
The 3090 is mocked throughout: only ffmpeg and the graphs posted to ComfyUI are real."""
import copy
import json
import shutil
import subprocess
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
SOLO = json.dumps({"subjects": [{"at": "only", "look": "bearded man, white shirt"}]})
BOXES = json.dumps({"boxes": [{"name": "Husband", "box": [100, 100, 500, 900]}]})


def good_check(names): return json.dumps({"same": {n: True for n in names}, "strangers": 0, "place_ok": True, "cut_off": False})


def bad_check(names, who): return json.dumps({"same": {n: (n != who) for n in names}, "strangers": 0, "place_ok": True, "cut_off": False})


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


def fake_writer(characters, shot_chars, places=PLACES, shot_places=None, framings=None, action=ACTION):
    """The shared fake director, plus what the asset path asks for: the places and each shot's place and framing."""
    base = make_fake(characters, shot_chars, appearance=LOOKS)
    n = len(shot_chars); pls = shot_places or [places[0]["id"] if places else ""] * n; frs = framings or ["medium"] * n

    def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        if "before anything is drawn. First" in system:
            o = {"kind": "story", "intent": "i", "audience": "a", "characters": copy.deepcopy(characters), "rules": ["r"], "open_details": ["d"], "title": "T", "narration_voice": "a neutral narrator",
                 "places": copy.deepcopy(places),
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


def vision(photo=SOLO, boxes=BOXES, checks=None):
    """The local vision model: what the photo shows, where the people are in it, and the verdict on each candidate frame (in order; the last answer repeats)."""
    seq = list(checks or [])
    asked = []

    def ask(c, png, text, temperature=0.1, max_tokens=700, json_mode=False):
        asked.append(text)
        if "Locate every subject" in text: return boxes
        if "reference character picture" in text: return seq.pop(0) if len(seq) > 1 else (seq[0] if seq else good_check(["Husband", "Pal"]))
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
    job = Job.create(Path(d) / "jobs", {"query": "q", "count": len(shot_chars), "aspect": "16:9", "video": True})
    if photo:
        p = Path(d) / "me.png"; p.write_bytes(png_bytes("white", 200, 300)); job.add_references([p])
    job.write("plan.json", {"count": len(shot_chars), "needs_web": False, "research_questions": [], "tone": "t", "narrated": True}); job.write("research.json", [])
    with mock.patch.object(llm, "ask_json", fake_writer(characters, shot_chars, **kw)), mock.patch.object(llm, "ask_about_image", side_effect=vision(photo=subjects)):
        director.direct(job, cfg or CFG, CAPS, feed=msgs.append)
    return job, job.read("items.json"), msgs


def run_pictures(job, cfg=None, checks=None, boxes=BOXES):
    """The picture stage with the 3090 mocked at comfy.run, so the real graphs (and the real prompts in them) are what the test sees."""
    graphs, uploads = [], []

    def run(base, wf, timeout=600, poll=1.0):
        graphs.append(wf); return png_bytes(COLORS[len(graphs) % len(COLORS)])
    look = vision(boxes=boxes, checks=checks)
    with mock.patch.object(comfy, "preflight"), mock.patch.object(comfy, "wait_until_free"), mock.patch.object(comfy, "edit_preflight"), \
         mock.patch.object(comfy, "run", side_effect=run), mock.patch.object(comfy, "upload", side_effect=lambda base, data, name: uploads.append((name, data)) or name), \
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
        self.assertEqual(it["items"][0]["film"]["action"], ACTION)                             # the scene's subject is the action; the place and the clothes come from the pictures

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
        self.assertEqual((g["5"]["inputs"]["width"], g["5"]["inputs"]["height"]), (1328, 744))          # the picture every shot copies: drawn at the keyframe size, not at the asset size
        self.assertTrue(all(GLOVES not in p for p in r["t2i"]))

    def test_a_character_without_a_photo_is_drawn_alone_and_every_place_is_drawn_empty(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]])
        r = run_pictures(job)
        pal = next(p for p in r["t2i"] if "Pal" in p)
        self.assertIn("alone, full body", pal); self.assertIn("plain light grey background", pal); self.assertTrue(pal.endswith("anime"))
        plate = next(p for p in r["t2i"] if "grandstands" in p)
        self.assertIn("Completely empty: no people and no animals anywhere.", plate)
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

    def test_a_photo_the_vision_model_cannot_place_is_used_whole_rather_than_redrawn(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"], ["hus"]])
        r = run_pictures(job, boxes="not json")
        self.assertFalse(any("Husband" in p for p in r["t2i"]), r["t2i"])
        self.assertFalse((job.dir / "assets" / "char_hus.png").exists())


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
                 filmset.compose_prompt(["the place"] + nms, nms, film["action"], film["framing"], spec["look"])]
        for p in built: self.assertLessEqual(len(p), filmset.PROMPT_CEILING, f"{len(p)}: {p[:60]}")

    def test_a_shot_with_nobody_in_it_keeps_the_place_and_asks_for_no_one(self):
        p = filmset.compose_prompt(["the place"], [], "wind moves the grass", "wide", "anime")
        self.assertTrue(p.startswith("Picture 1 is the place.")); self.assertIn("no people and no animals", p); self.assertNotIn("Put  into", p)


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
        self.assertEqual(len([p for p in r["edit"] if p.startswith("Picture 1 is the place.")]), CFG["edit"]["candidates"])
        self.assertEqual(rep[-1]["attempt"], 2); self.assertIs(rep[-1]["ok"], False); self.assertEqual(rep[-1]["problems"], ["Pal does not match their reference"])     # result.json reads the last row

    def test_the_question_puts_the_references_above_the_frame_and_asks_about_the_frame_only(self):
        job, it, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus", "pal"]])
        r = run_pictures(job)
        ask = next(a for a in r["asked"] if "reference character picture" in a)
        self.assertIn("The top strip of this image shows 2 reference character picture(s), left to right: Husband, Pal.", ask)
        self.assertIn("Answer about the frame below only", ask); self.assertIn('"Husband": true or false', ask); self.assertIn("the setting of the frame is the race track", ask)
        self.assertIn("same creature as its reference", ask)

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


if __name__ == "__main__":
    unittest.main()
