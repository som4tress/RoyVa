"""A subject without a photo (a person, an animal, a car) is drawn ONCE as a neutral portrait, and that portrait is the reference for every later picture that shows it: the same path that carries a user's photos.
A user's own photos must keep working exactly as before (see test_reference_photo and test_baseline_single_voice); portraits only ever get the numbers after the user's photos."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import comfy, config, director, guard, llm, pipeline
from img_video.jobs import Job
from test_director_cast import CAPS, CFG, ONE, TWO, make_fake
from test_reference_photo import COUPLE, photo

PORTRAIT_CLAUSE = "Only the subjects come from the references; their pose and the camera angle follow the scene."


def cfg_with(**pipeline_over):
    c = copy.deepcopy(CFG); c["pipeline"] = {**(c.get("pipeline") or {}), "subject_portraits": True, "portrait_layout": "separate", **pipeline_over}
    if c["pipeline"].get("portrait_layout") == "sheet": c["director"]["take_quality"] = False          # cast sheets are the old director's; with take quality every character gets its own portrait
    return c


def direct(characters, shot_chars, cfg=None, photos=None, llm_fn=None, count=None):
    cfg = cfg or cfg_with(subject_portraits=True)                  # test_director_cast pins the old text-only path with the switch off; these tests are about it being on
    """Runs the director; returns (direction, items, the messages it fed to the picture stage)."""
    msgs = []
    with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", llm_fn or make_fake(characters, shot_chars)), \
         mock.patch.object(llm, "ask_about_image", side_effect=list(photos or [])):
        (Path(d) / "jobs").mkdir(); job = Job.create(Path(d) / "jobs", {"query": "q", "count": len(shot_chars), "aspect": "16:9", "video": True})
        if photos: job.add_references([photo(d, f"p{k}.jpg") for k in range(1, len(photos) + 1)])
        job.write("plan.json", {"count": len(shot_chars), "needs_web": False, "research_questions": [], "tone": "t", "narrated": True}); job.write("research.json", [])
        director.direct(job, cfg, CAPS, feed=msgs.append); return job.read("direction.json"), job.read("items.json"), msgs


def neutral_scenes(fake):
    """The shared fake writer names Harry in every scene, which the rule 'a character shown in the scene is in the shot' (test_scene_mentions) rightly acts on; tests about which shots carry which portrait use scenes that name nobody."""
    def wrapped(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        if "ONE shot" in system:
            o = {"rules_applied": "r", "scene": {"subject": "Two figures stand in a torch-lit corridor", "setting": "stone corridor, low angle", "colors": "warm orange, deep blue"}, "caption": "cap", "motion": "pan", "narration": "line"}
            err = check(o) if check else None; err = check(o) if err and "repeats line" in err else err; assert err is None, err; return o
        return fake(c, system, user, temperature, max_tokens, check, attempts)
    return wrapped


class PortraitWording(unittest.TestCase):
    C = {"name": "Red Car", "appearance": "Sleek matte red coupe with black racing stripes"}

    def test_the_framing_fits_any_subject_not_just_a_person(self):
        p = director.portrait_prompt(self.C, "anime")
        self.assertNotIn("upper body", p); self.assertTrue(p.startswith("Red Car: Sleek matte red coupe")); self.assertIn("plain neutral studio background", p.lower()); self.assertIn("three-quarter view", p); self.assertNotIn("facing the camera", p); self.assertIn("sharp focus", p)

    def test_motion_blur_in_the_videos_look_does_not_reach_the_portrait(self):
        p = director.portrait_prompt(self.C, "Cinematic photorealism with motion blur and dramatic contrast")
        self.assertNotIn("blur", p.lower()); self.assertIn("Cinematic photorealism", p); self.assertIn("dramatic contrast", p)
        self.assertNotIn("  ", p); self.assertNotIn(" and and ", p); self.assertNotIn(",,", p)

    def test_a_look_without_blur_words_is_kept_exactly(self):
        for look in ("anime", "Photographic realism, warm film grain", "watercolor illustration with soft edges"): self.assertTrue(director.portrait_prompt(self.C, look).endswith(look), look)

    def test_a_look_that_is_only_blur_leaves_no_dangling_comma(self):
        p = director.portrait_prompt(self.C, "motion blur"); self.assertFalse(p.rstrip().endswith(",")); self.assertNotIn("blur", p.lower())


class PortraitSelection(unittest.TestCase):
    def test_a_recurring_subject_gets_a_portrait_and_every_shot_with_them_uses_it(self):
        dr, it, msgs = direct(ONE, [["harry"], ["harry"], ["harry"]])
        self.assertEqual([m[0] for m in msgs][:2], ["portraits", "style"])                             # known before the first shot, so the picture stage can draw them first
        spec = msgs[0][1]; self.assertEqual(len(spec), 1); self.assertEqual((spec[0]["number"], spec[0]["id"], spec[0]["name"]), (1, "harry", "Harry"))
        self.assertEqual(it["portraits"], spec); self.assertTrue(all(x["refs"] == [1] for x in it["items"]))
        c = dr["cast"][0]; self.assertTrue(c["portrait"] and c["photo"]); self.assertEqual(c["photos"], [1])

    def test_the_portrait_prompt_is_the_subjects_words_on_a_plain_background_in_the_videos_look(self):
        _, it, _ = direct(ONE, [["harry"], ["harry"]]); p = it["portraits"][0]["prompt"]
        self.assertTrue(p.startswith("Harry: ") and "plain" in p.lower() and "three-quarter" in p and "anime" in p); self.assertLessEqual(len(p), CFG["limits"]["image_prompt_chars"])

    def test_the_picture_prompts_name_the_reference_and_say_what_comes_from_it(self):
        _, it, _ = direct(ONE, [["harry"], ["harry"]]); p = it["items"][0]["image_prompt"]
        self.assertIn("Harry (reference image 1)", p); self.assertIn(PORTRAIT_CLAUSE, p)

    def test_two_subjects_get_numbers_in_order_and_a_shot_with_both_sends_both(self):
        dr, it, msgs = direct(TWO, [["harry"], ["harry", "ginny"], ["ginny"]], llm_fn=neutral_scenes(make_fake(TWO, [["harry"], ["harry", "ginny"], ["ginny"]])))
        self.assertEqual([(x["number"], x["id"]) for x in msgs[0][1]], [(1, "harry"), (2, "ginny")]); self.assertEqual([x["refs"] for x in it["items"]], [[1], [1, 2], [2]])

    def test_a_subject_that_appears_once_gets_no_portrait(self):
        dr, it, msgs = direct(TWO, [["harry"], ["harry"], ["harry", "ginny"]])
        self.assertEqual([x["id"] for x in msgs[0][1]], ["harry"]); self.assertNotIn("portrait", next(c for c in dr["cast"] if c["id"] == "ginny"))

    def test_the_most_used_subjects_win_when_there_are_more_than_the_cap(self):
        chars = [{"id": f"c{i}", "name": f"C{i}", "origin": "invented", "role": "r", "main": i == 0} for i in range(6)]
        shots = [[f"c{i}" for i in range(6)], [f"c{i}" for i in range(6)], ["c0", "c1"]]
        _, it, msgs = direct(chars, shots, cfg_with(max_portraits=3), llm_fn=make_fake(chars, shots, appearance={f"c{i}": f"look {i}" for i in range(6)}))
        self.assertEqual([x["id"] for x in msgs[0][1]], ["c0", "c1", "c2"])

    def test_the_switch_turns_it_all_off_and_leaves_the_old_output(self):
        dr, it, msgs = direct(ONE, [["harry"], ["harry"]], cfg_with(subject_portraits=False))
        self.assertNotIn("portraits", it); self.assertEqual([m[0] for m in msgs][:1], ["style"]); self.assertTrue(all("refs" not in x and "reference image" not in x["image_prompt"] for x in it["items"]))
        self.assertFalse(any(c.get("portrait") for c in dr["cast"]))

    def test_no_cast_no_portraits_and_the_local_backend_gets_none(self):
        _, it, msgs = direct([], [[], []]); self.assertNotIn("portraits", it)
        local = copy.deepcopy(CFG); local["image"] = dict(local["image"], backend="qwen-image-local")
        _, it, _ = direct(ONE, [["harry"], ["harry"]], local); self.assertNotIn("portraits", it)


class UserPhotosKeepTheirPath(unittest.TestCase):
    CHARS = [{"id": "hus", "name": "Husband", "origin": "named", "role": "lead", "main": True, "in": ["1.1"]}, {"id": "wait", "name": "Waiter", "origin": "invented", "role": "waiter"}]

    def test_portraits_are_numbered_after_the_users_photos_and_the_person_in_the_photo_gets_none(self):
        dr, it, msgs = direct(self.CHARS, [["hus", "wait"], ["hus", "wait"], ["hus"]], photos=[COUPLE])
        self.assertEqual([(x["number"], x["id"]) for x in msgs[0][1]], [(2, "wait")])              # photo 1 is the user's; the portrait is 2
        hus = next(c for c in dr["cast"] if c["id"] == "hus"); self.assertEqual((hus["photo"], hus["photos"]), (True, [1])); self.assertNotIn("portrait", hus)
        self.assertEqual([sorted(x["refs"]) for x in it["items"]], [[1, 2], [1, 2], [1]])                    # which of the two goes first is the existing greedy choice

    def test_without_portraits_the_photo_job_output_is_exactly_what_it_was(self):
        off = direct(self.CHARS, [["hus", "wait"], ["hus", "wait"], ["hus"]], cfg_with(subject_portraits=False), photos=[COUPLE])
        self.assertTrue(all(x["refs"] == [1] for x in off[1]["items"][:3])); self.assertNotIn("portraits", off[1])              # exactly the photo-only references of before

    def test_the_clause_for_photo_people_is_unchanged_and_portraits_have_their_own(self):
        person = {"id": "a", "name": "A", "photo": True, "photos": [1], "kind": "person"}; port = {"id": "p", "name": "P", "photo": True, "photos": [2], "portrait": True}
        self.assertEqual(director.ref_clause([person], ["a"]), director.REF_CLAUSE); self.assertEqual(director.ref_clause([person, port], ["a", "p"]), PORTRAIT_CLAUSE); self.assertEqual(director.ref_clause([port], ["p"]), PORTRAIT_CLAUSE)


class PictureStage(unittest.TestCase):
    def run_images(self, items, portraits, user_photos=0, fail_on=None):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "jobs").mkdir(); job = Job.create(Path(d) / "jobs", {"query": "q", "count": len(items), "aspect": "1:1"})
            if user_photos: job.add_references([photo(d, f"u{k}.jpg") for k in range(user_photos)])
            job.write("plan.json", {"count": len(items), "needs_web": False, "research_questions": [], "tone": "t"})
            calls, uploads = [], []
            def gen(base, c, prompt, w, h, seed, **kw):
                calls.append((prompt, kw))
                if fail_on and fail_on in prompt: raise comfy.ComfyError("boom")
                return b"PNG-" + str(len(calls)).encode(), 0.1
            src = type("S", (), {"style": "STYLE", "portraits": portraits, "items": lambda self: enumerate(items, 1)})()
            with mock.patch.object(comfy, "preflight"), mock.patch.object(comfy, "wait_until_free"), mock.patch.object(comfy, "generate_image", side_effect=gen), \
                 mock.patch.object(comfy, "upload", side_effect=lambda base, data, name: uploads.append((name, data)) or name):
                try: pipeline._images(job, CFG, CAPS, src); err = None
                except Exception as e: err = e                                                          # noqa: BLE001
                pd = job.dir / "portraits"; files = {p.name: p.read_bytes() for p in pd.iterdir()} if pd.exists() else None
                return calls, uploads, files, err

    PORT = [{"number": 1, "id": "m", "name": "Maya", "prompt": "Maya: tall, red coat. Plain studio background"}]

    def test_the_portrait_is_drawn_first_without_references_then_uploaded_and_sent_with_the_shots_that_show_it(self):
        items = [{"topic": "a", "caption": "c", "image_prompt": "s1", "refs": [1]}, {"topic": "b", "caption": "c", "image_prompt": "s2"}, {"topic": "c", "caption": "c", "image_prompt": "s3", "refs": [1]}]
        calls, uploads, files, err = self.run_images(items, self.PORT); self.assertIsNone(err)
        self.assertTrue(calls[0][0].startswith("Maya: tall, red coat")); self.assertEqual(calls[0][1], {})                            # first, plain text-to-image
        self.assertEqual(list(files), ["1.png"]); self.assertEqual(len(uploads), 1); self.assertEqual(uploads[0][1], files["1.png"])
        self.assertEqual([c[1].get("refs") for c in calls[1:]], [[uploads[0][0]], None, [uploads[0][0]]])

    def test_the_users_photos_come_first_in_the_upload_order_so_the_numbers_still_match(self):
        items = [{"topic": "a", "caption": "c", "image_prompt": "s1", "refs": [1, 2]}]
        calls, uploads, files, err = self.run_images(items, [dict(self.PORT[0], number=2)], user_photos=1); self.assertIsNone(err)
        self.assertEqual(len(uploads), 2); self.assertTrue(uploads[0][0].endswith(".jpg") and uploads[0][0].startswith("ref_")); self.assertEqual(uploads[1][1], files["2.png"])
        self.assertEqual(calls[-1][1]["refs"], [uploads[0][0], uploads[1][0]])

    def test_a_source_without_portraits_behaves_as_before(self):
        calls, uploads, files, err = self.run_images([{"topic": "a", "caption": "c", "image_prompt": "s1"}], []); self.assertEqual((uploads, [c[1] for c in calls], err, files), ([], [{}], None, None))

    def test_a_failed_portrait_stops_the_job_instead_of_drawing_pictures_that_cite_a_missing_reference(self):
        calls, uploads, files, err = self.run_images([{"topic": "a", "caption": "c", "image_prompt": "s1", "refs": [1]}], self.PORT, fail_on="Maya")
        self.assertIsInstance(err, comfy.ComfyError); self.assertEqual(len(calls), 1)


class CastSheet(unittest.TestCase):
    def test_with_take_quality_each_character_has_its_own_portrait_so_a_one_character_shot_carries_only_that_one(self):
        c = copy.deepcopy(CFG); c["pipeline"] = {**(c.get("pipeline") or {}), "subject_portraits": True, "portrait_layout": "sheet"}         # the sheet setting is ignored with take quality
        dr, it, msgs = direct(TWO, [["harry"], ["harry", "ginny"], ["ginny"]], c, llm_fn=neutral_scenes(make_fake(TWO, [["harry"], ["harry", "ginny"], ["ginny"]])))
        spec = msgs[0][1]; self.assertEqual([x.get("sheet") for x in spec], [None, None]); self.assertEqual(len(spec), 2)
        self.assertEqual([len(x["refs"]) for x in it["items"]], [1, 2, 1])

    def sheet(self, chars, shots, **over):
        return direct(chars, shots, cfg_with(portrait_layout="sheet", **over), llm_fn=neutral_scenes(make_fake(chars, shots)))

    def test_two_subjects_share_one_reference_and_every_shot_carries_only_that_one(self):
        dr, it, msgs = self.sheet(TWO, [["harry"], ["harry", "ginny"], ["ginny"]])
        spec = msgs[0][1]; self.assertEqual(len(spec), 1); self.assertEqual((spec[0]["number"], spec[0]["ids"], spec[0]["names"]), (1, ["harry", "ginny"], ["Harry", "Ginny"])); self.assertEqual(spec[0]["name"], "Harry and Ginny")
        self.assertTrue(spec[0]["sheet"]); self.assertEqual([x["refs"] for x in it["items"]], [[1], [1], [1]])

    def test_each_subject_gets_a_side_as_a_pointer_like_two_people_in_one_photo(self):
        dr, it, msgs = self.sheet(TWO, [["harry"], ["harry", "ginny"], ["ginny"]])
        by = {c["id"]: c for c in dr["cast"]}; self.assertEqual(by["harry"]["photos"], [1]); self.assertIn("left", by["harry"]["pointers"].values()); self.assertIn("right", by["ginny"]["pointers"].values())
        self.assertIn("Harry (left in reference image 1)", it["items"][0]["image_prompt"]); self.assertIn("Ginny (right in reference image 1)", it["items"][2]["image_prompt"]); self.assertIn(PORTRAIT_CLAUSE, it["items"][1]["image_prompt"])

    def test_the_sheet_prompt_has_both_descriptions_their_sides_a_three_quarter_view_and_fits(self):
        _, it, msgs = self.sheet(TWO, [["harry"], ["harry", "ginny"], ["ginny"]]); p = msgs[0][1][0]["prompt"]
        self.assertTrue(p.startswith("Harry: ") and "Ginny: " in p); self.assertIn("Harry on the left", p); self.assertIn("Ginny on the right", p); self.assertIn("three-quarter view", p); self.assertIn("sharp focus", p)
        self.assertNotIn("upper body", p); self.assertLessEqual(len(p), CFG["limits"]["image_prompt_chars"])

    def test_one_subject_gets_a_plain_single_portrait_even_in_sheet_layout(self):
        _, it, msgs = self.sheet(ONE, [["harry"], ["harry"]]); spec = msgs[0][1]; self.assertEqual(len(spec), 1); self.assertNotIn("Side by side", spec[0]["prompt"]); self.assertEqual(spec[0]["ids"], ["harry"]); self.assertFalse(spec[0].get("sheet"))
        self.assertIn("Harry (reference image 1)", it["items"][0]["image_prompt"])

    def test_more_than_two_subjects_use_more_sheets_two_to_a_sheet(self):
        chars = [{"id": f"c{i}", "name": f"C{i}", "origin": "invented", "role": "r", "main": i == 0} for i in range(3)]; shots = [[f"c{i}" for i in range(3)]] * 3
        fake = neutral_scenes(make_fake(chars, shots, appearance={f"c{i}": f"look {i}" for i in range(3)}))
        _, it, msgs = direct(chars, shots, cfg_with(portrait_layout="sheet"), llm_fn=fake); spec = msgs[0][1]
        self.assertEqual([(x["number"], x["ids"]) for x in spec], [(1, ["c0", "c1"]), (2, ["c2"])]); self.assertTrue(all(sorted(x["refs"]) == [1, 2] for x in it["items"]))

    def test_the_sheets_come_after_the_users_photos(self):
        chars = [{"id": "hus", "name": "Husband", "origin": "named", "role": "lead", "main": True, "in": ["1.1"]}, {"id": "w", "name": "Waiter", "origin": "invented", "role": "w"}, {"id": "c", "name": "Cook", "origin": "invented", "role": "c"}]
        shots = [["hus", "w", "c"]] * 3
        _, it, msgs = direct(chars, shots, cfg_with(portrait_layout="sheet"), photos=[COUPLE], llm_fn=neutral_scenes(make_fake(chars, shots)))
        self.assertEqual([(x["number"], x["ids"]) for x in msgs[0][1]], [(2, ["w", "c"])]); self.assertTrue(all(2 in x["refs"] and 1 in x["refs"] for x in it["items"]))

    def test_separate_layout_is_the_portrait_per_subject_of_before(self):
        _, it, msgs = direct(TWO, [["harry"], ["harry", "ginny"], ["ginny"]], cfg_with(portrait_layout="separate"), llm_fn=neutral_scenes(make_fake(TWO, [["harry"], ["harry", "ginny"], ["ginny"]])))
        self.assertEqual([(x["number"], x["id"], x["ids"]) for x in msgs[0][1]], [(1, "harry", ["harry"]), (2, "ginny", ["ginny"])])


class SheetSize(unittest.TestCase):
    def test_a_sheet_is_wide_enough_for_two_faces_and_a_landscape_picture_keeps_its_size(self):
        self.assertEqual(pipeline.sheet_size(640, 640), (1024, 640)); self.assertEqual(pipeline.sheet_size(360, 640), (1024, 640)); self.assertEqual(pipeline.sheet_size(640, 360), (640, 360)); self.assertEqual(pipeline.sheet_size(1024, 576), (1024, 576))

    def test_the_stage_draws_a_sheet_at_the_sheet_size_and_a_single_portrait_at_the_picture_size(self):
        sizes = []
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "jobs").mkdir(); job = Job.create(Path(d) / "jobs", {"query": "q", "count": 1, "aspect": "1:1"}); job.write("plan.json", {"count": 1})
            def gen(base, c, prompt, w, h, seed, **kw): sizes.append((prompt[:4], w, h)); return b"P", 0.1
            ports = [{"number": 1, "id": "a", "ids": ["a", "b"], "name": "A and B", "names": ["A", "B"], "prompt": "Both: x", "sheet": True}, {"number": 2, "id": "c", "ids": ["c"], "name": "C", "names": ["C"], "prompt": "Solo: y"}]
            src = type("S", (), {"style": "S", "portraits": ports, "items": lambda self: enumerate([{"topic": "a", "caption": "c", "image_prompt": "s1", "refs": [1, 2]}], 1)})()
            with mock.patch.object(comfy, "preflight"), mock.patch.object(comfy, "wait_until_free"), mock.patch.object(comfy, "generate_image", side_effect=gen), mock.patch.object(comfy, "upload", return_value="n"):
                pipeline._images(job, cfg_with(), CAPS, src)
        pw, ph = pipeline.picture_size(cfg_with(), CAPS, {"aspect": "1:1"}); self.assertEqual(sizes[0], ("Both", *pipeline.sheet_size(pw, ph))); self.assertEqual(sizes[1], ("Solo", pw, ph)); self.assertEqual(sizes[2][1:], (pw, ph))


class Sources(unittest.TestCase):
    def test_the_feed_source_keeps_the_portraits_and_the_list_source_reads_them(self):
        s = pipeline.FeedSource(); s.put(("portraits", [{"number": 1}])); s.put(("style", "ST")); s.put(("shot", {"topic": "t"})); self.assertTrue(s.first()); self.assertEqual((s.portraits, s.style), ([{"number": 1}], "ST"))
        self.assertEqual(pipeline.FeedSource().portraits, [])
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 1, "aspect": "1:1"}); job.write("items.json", {"items": [{"topic": "t"}], "portraits": [{"number": 1}]}); job.write("direction.json", {"style_line": "S"})
            self.assertEqual(pipeline.ListSource(job).portraits, [{"number": 1}])
            job.write("items.json", {"items": [{"topic": "t"}]}); self.assertEqual(pipeline.ListSource(job).portraits, [])


class Defaults(unittest.TestCase):
    def test_the_shipped_config_has_portraits_on_with_a_cap_and_a_layout(self):
        cfg, _ = config.load(); self.assertIs(cfg["pipeline"]["subject_portraits"], True); self.assertEqual(cfg["pipeline"]["max_portraits"], 4); self.assertIn(cfg["pipeline"]["portrait_layout"], ("sheet", "separate")); self.assertEqual(cfg["pipeline"]["sheet_subjects"], 2)


class VoiceStageFingerprint(unittest.TestCase):
    def test_a_storyboard_without_speakers_has_the_old_input_and_speakers_change_it(self):
        sb = {"shots": [{"i": 1, "narration": "a"}, {"i": 2, "narration": "b"}]}
        self.assertEqual(pipeline._voice_inputs(CFG, sb), dict(v=pipeline.VIDEO_V["voice"], narration=["a", "b"], voice=CFG["voice"]))
        two = {"shots": [{"i": 1, "narration": "a", "speaker": "x", "voice_ref": "/r/f.wav", "exaggeration": 0.4, "cfg_weight": 0.5}, {"i": 2, "narration": "b", "speaker": "y", "voice_ref": "/r/m.wav", "exaggeration": 0.4, "cfg_weight": 0.5}]}
        swapped = {"shots": [dict(two["shots"][0], speaker="y", voice_ref="/r/m.wav"), dict(two["shots"][1], speaker="x", voice_ref="/r/f.wav")]}
        self.assertNotEqual(pipeline._voice_inputs(CFG, two), pipeline._voice_inputs(CFG, swapped)); self.assertNotEqual(pipeline._voice_inputs(CFG, two), pipeline._voice_inputs(CFG, sb))


if __name__ == "__main__":
    unittest.main()
