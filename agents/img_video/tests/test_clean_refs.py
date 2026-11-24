"""Clean references. A reference photo carries its whole room into the pictures (measured: a pet photo's living room in 6 of 9 pictures; the model takes the photo as the canvas, and no sentence of text overrides it).
So, for an attached photo that shows only animals or things (never a person), the picture stage first redraws them alone on a plain background, with the photo as the reference, and that picture replaces the photo as the reference of every shot
(same number, so every pointer and label stays). Photos of people are untouched (their faces must not drift), and a failed redraw falls back to the original photo."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import comfy, director, pipeline
from img_video.jobs import Job
from test_director_cast import CAPS, CFG
from test_portraits import cfg_with, direct
from test_reference_photo import CAR, COUPLE, photo

DOG = json.dumps({"subjects": [{"at": "only", "kind": "animal", "what": "chocolate labrador dog", "look": "solid dark brown coat, floppy ears"}]})
MIXED = json.dumps({"subjects": [{"at": "left", "look": "short dark hair, white shirt"}, {"at": "right", "kind": "animal", "what": "dog", "look": "brown coat"}]})
PET = [{"id": "leo", "name": "Leo", "origin": "named", "role": "the dog", "main": True, "in": ["1.1"]}]
CAR_CHAR = [{"id": "car", "name": "the red car", "origin": "named", "role": "hero", "main": True, "in": ["1.1"]}]
HUS = [{"id": "hus", "name": "Husband", "origin": "named", "role": "lead", "main": True, "in": ["1.1"]}, {"id": "wife", "name": "Wife", "origin": "named", "role": "wife", "main": False, "in": ["1.2"]}]
SHOTS = [["leo"], ["leo"], ["leo"]]


class Director(unittest.TestCase):
    def test_a_pet_photo_gets_a_clean_reference_to_draw(self):
        _, it, msgs = direct(PET, SHOTS, photos=[DOG]); cl = it["cleans"]; self.assertEqual(len(cl), 1); self.assertEqual(cl[0]["number"], 1)
        p = cl[0]["prompt"].lower(); self.assertIn("chocolate labrador dog", p); self.assertIn("solid dark brown coat", p); self.assertIn("plain", p); self.assertIn("reference image 1", p)
        self.assertLessEqual(len(cl[0]["prompt"]), CFG["limits"]["image_prompt_chars"])
        for w in ("sitting", "table", "room", "sofa"): self.assertNotIn(w, p)

    def test_the_message_reaches_the_picture_stage_before_the_style(self):
        _, it, msgs = direct(PET, SHOTS, photos=[DOG]); kinds = [m[0] for m in msgs]; self.assertIn("cleans", kinds); self.assertLess(kinds.index("cleans"), kinds.index("style")); self.assertEqual([m[1] for m in msgs if m[0] == "cleans"][0], it["cleans"])

    def test_a_car_photo_gets_one_too(self):
        _, it, _ = direct(CAR_CHAR, [["car"], ["car"]], photos=[CAR]); self.assertEqual([c["number"] for c in it["cleans"]], [1]); self.assertIn("red sports car", it["cleans"][0]["prompt"])

    def test_a_photo_of_people_is_left_exactly_as_before(self):
        a = direct(HUS, [["hus", "wife"], ["hus"], ["wife"]], photos=[COUPLE]); b = direct(HUS, [["hus", "wife"], ["hus"], ["wife"]], cfg_with(clean_references=False), photos=[COUPLE])
        self.assertNotIn("cleans", a[1]); self.assertEqual(a[1], b[1])

    def test_a_photo_with_a_person_and_a_pet_is_left_alone(self):
        _, it, _ = direct(PET, SHOTS, photos=[MIXED]); self.assertNotIn("cleans", it)

    def test_a_photo_that_shows_nothing_or_that_no_character_uses_gets_none(self):
        _, it, _ = direct(PET, SHOTS, photos=['{"subjects": []}']); self.assertNotIn("cleans", it)
        an = {"characters": [{"id": "x", "photos": []}]}; self.assertEqual(director.clean_references(CFG, {"references": ["a"]}, an, [director._parse_subjects(DOG)]), [])      # no character uses photo 1

    def test_the_switch_turns_it_off_and_leaves_the_old_output(self):
        a = direct(PET, SHOTS, photos=[DOG]); b = direct(PET, SHOTS, cfg_with(clean_references=False), photos=[DOG])
        self.assertNotIn("cleans", b[1]); self.assertEqual({k: v for k, v in a[1].items() if k != "cleans"}, b[1])

    def test_the_local_backend_gets_none(self):
        local = copy.deepcopy(CFG); local["image"] = dict(local["image"], backend="qwen-image-local"); local["pipeline"] = dict(local["pipeline"], subject_portraits=False)
        _, it, _ = direct(PET, SHOTS, local, photos=[DOG]); self.assertNotIn("cleans", it)

    def test_the_shot_prompts_and_references_are_unchanged_by_it(self):
        a = direct(PET, SHOTS, photos=[DOG])[1]; b = direct(PET, SHOTS, cfg_with(clean_references=False), photos=[DOG])[1]
        self.assertEqual([x["image_prompt"] for x in a["items"]], [x["image_prompt"] for x in b["items"]]); self.assertEqual([x.get("refs") for x in a["items"]], [x.get("refs") for x in b["items"]])


class PictureStage(unittest.TestCase):
    ITEMS = [{"topic": "a", "caption": "c", "image_prompt": "s1", "refs": [1]}, {"topic": "b", "caption": "c", "image_prompt": "s2", "refs": [1]}]
    CLEAN = [{"number": 1, "prompt": "Leo: dog. Only the dog comes from reference image 1. Plain background"}]

    def run_images(self, cleans, fail_clean=False, portraits=None):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "jobs").mkdir(); job = Job.create(Path(d) / "jobs", {"query": "q", "count": 2, "aspect": "1:1"}); job.add_references([photo(d, "leo.jpg")])
            job.write("plan.json", {"count": 2, "needs_web": False, "research_questions": [], "tone": "t"}); calls, uploads, logs = [], [], []; job.log = logs.append
            def gen(base, c, prompt, w, h, seed, **kw):
                calls.append((prompt, kw))
                if fail_clean and prompt.startswith("Leo:"): raise comfy.ComfyError("boom")
                return b"PNG-" + str(len(calls)).encode(), 0.1
            src = type("S", (), {"style": "STYLE", "portraits": portraits or [], "cleans": cleans, "items": lambda self: enumerate(self_items, 1)})(); self_items = self.ITEMS
            with mock.patch.object(comfy, "preflight"), mock.patch.object(comfy, "wait_until_free"), mock.patch.object(comfy, "generate_image", side_effect=gen), \
                 mock.patch.object(comfy, "upload", side_effect=lambda base, data, name: uploads.append((name, data)) or name):
                pipeline._images(job, CFG, CAPS, src); cd = job.dir / "clean"; files = {p.name: p.read_bytes() for p in cd.iterdir()} if cd.exists() else {}
            return calls, uploads, files, logs

    def test_the_clean_reference_is_drawn_first_from_the_photo_and_replaces_it_for_the_shots(self):
        calls, uploads, files, _ = self.run_images(self.CLEAN)
        self.assertTrue(calls[0][0].startswith("Leo:")); self.assertEqual(len(calls[0][1]["refs"]), 1)                               # drawn with the photo as its reference, before any shot
        self.assertEqual(list(files), ["1.png"]); orig, clean = uploads[0], uploads[1]; self.assertTrue(orig[0].endswith(".jpg") and clean[1] == files["1.png"])
        self.assertEqual([c[1]["refs"] for c in calls[1:]], [[clean[0]], [clean[0]]])                                           # the shots get the clean picture, never the original photo

    def test_without_cleans_the_stage_is_exactly_what_it_was(self):
        calls, uploads, files, _ = self.run_images([]); self.assertEqual(files, {}); self.assertEqual(len(uploads), 1); self.assertTrue(uploads[0][0].endswith(".jpg"))
        self.assertEqual([c[1]["refs"] for c in calls], [[uploads[0][0]], [uploads[0][0]]])

    def test_a_failed_clean_reference_falls_back_to_the_photo_and_the_job_goes_on(self):
        calls, uploads, files, logs = self.run_images(self.CLEAN, fail_clean=True); self.assertEqual(files, {})
        self.assertEqual(len(uploads), 2); self.assertTrue(uploads[0][0].startswith("orig_") and uploads[1][0].startswith("ref_") and uploads[0][1] == uploads[1][1])      # the photo itself is then uploaded as the reference
        self.assertEqual([c[1]["refs"] for c in calls[1:]], [[uploads[1][0]], [uploads[1][0]]]); self.assertTrue(any("clean reference" in m and "original" in m for m in logs), logs)

    def test_the_numbers_of_the_portraits_after_it_still_match(self):
        port = [{"number": 2, "id": "h", "name": "Harry", "prompt": "Harry: x. Plain"}]
        calls, uploads, files, _ = self.run_images(self.CLEAN, portraits=port)
        names = [u[0] for u in uploads]; self.assertEqual(sum(1 for n in names if n.startswith("ref_")), 2)                          # the user's slot (the clean picture) then the portrait: positions 1 and 2 kept
        self.assertEqual([u[1] for u in uploads if u[0].startswith("ref_")][0], files["1.png"])


if __name__ == "__main__": unittest.main()
