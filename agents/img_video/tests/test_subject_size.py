"""A subject with a reference photo must be large enough in the first picture to keep its identity (measured 2026-11-25 on the couple pictures: faces 3% of the frame width gave a likeness score of 0.13-0.37, 5-8% about 0.4-0.6, 10% or more 0.7-0.86).
Generic: keyed on the KIND of the reference photo (person: faces, animal: heads, object: the whole thing), measured by the local vision model (validated against a face detector on 9 pictures: within about 1 point of the truth).
A picture that fails is redrawn with a "framed closer" sentence; the planner is told the same rule."""
import copy
import json
import unittest
from unittest import mock
from pathlib import Path

from img_video import llm, takes, verify
from test_director_cast import CAPS, CFG

FLOORS = {"person": 8, "animal": 8, "object": 50}


def faces(*widths_pct): return json.dumps({"boxes": [{"name": f"s{i}", "box": [100, 100, 100 + int(w * 10), 300]} for i, w in enumerate(widths_pct)]})


def size(answer, subjects):
    with mock.patch.object(llm, "ask_about_image", return_value=answer): return verify.check_size(CFG["llm"], b"png", subjects, FLOORS)


class Measure(unittest.TestCase):
    def test_people_pass_when_the_largest_face_reaches_the_floor_and_the_second_is_not_far_behind(self):
        self.assertEqual(size(faces(11.6, 9.6), [{"kind": "person", "name": "man"}]), [])

    def test_people_fail_when_every_face_is_small(self):
        f = size(faces(3.6, 2.8), [{"kind": "person", "name": "man"}]); self.assertEqual(len(f), 1); self.assertEqual((f[0]["kind"], f[0]["floor"]), ("person", 8)); self.assertAlmostEqual(f[0]["pct"], 3.6, 0)

    def test_people_fail_when_the_largest_is_just_under_the_floor_or_the_second_is_much_smaller(self):
        self.assertEqual(len(size(faces(7.5, 5.7), [{"kind": "person", "name": "p"}])), 1); self.assertEqual(len(size(faces(12, 3), [{"kind": "person", "name": "p"}])), 1)

    def test_an_animals_head_and_an_objects_whole_have_their_own_floors(self):
        self.assertEqual(size(faces(10), [{"kind": "animal", "name": "dog"}]), []); self.assertEqual(len(size(faces(4), [{"kind": "animal", "name": "dog"}])), 1)
        self.assertEqual(size(faces(65), [{"kind": "object", "name": "red car"}]), []); f = size(faces(30), [{"kind": "object", "name": "red car"}]); self.assertEqual((f[0]["kind"], f[0]["name"], f[0]["floor"]), ("object", "red car", 50))

    def test_an_answer_that_cannot_be_read_or_has_no_box_never_fails_a_picture(self):
        for bad in ("not json", json.dumps({}), json.dumps({"boxes": []}), json.dumps({"boxes": [{"name": "x", "box": "?"}]}), json.dumps([1, 2])): self.assertEqual(size(bad, [{"kind": "person", "name": "p"}]), [], bad)
        with mock.patch.object(llm, "ask_about_image", side_effect=RuntimeError("down")): self.assertEqual(verify.check_size(CFG["llm"], b"p", [{"kind": "person", "name": "p"}], FLOORS), [])

    def test_one_question_per_kind_and_no_subjects_means_no_call(self):
        with mock.patch.object(llm, "ask_about_image", return_value=faces(12, 10)) as ask:
            verify.check_size(CFG["llm"], b"p", [{"kind": "person", "name": "a"}, {"kind": "person", "name": "b"}, {"kind": "animal", "name": "c"}], FLOORS); self.assertEqual(ask.call_count, 2)
            ask.reset_mock(); verify.check_size(CFG["llm"], b"p", [], FLOORS); ask.assert_not_called()

    def test_the_questions_name_no_topic(self):
        low = (verify.SIZE_ASK + " ".join(verify.SIZE_PARTS.values())).lower()
        for w in ("paris", "dog", "harry", "hogwarts", "couple", "leo", "news", "weather", "dance"): self.assertNotIn(w, low)


class Retry(unittest.TestCase):
    def test_the_closer_sentence_is_generic_per_kind(self):
        self.assertIn("chest", takes.closer_text([{"kind": "person", "name": "p", "pct": 3, "floor": 8}]).lower())
        self.assertIn("head", takes.closer_text([{"kind": "animal", "name": "a", "pct": 3, "floor": 8}]).lower())
        t = takes.closer_text([{"kind": "object", "name": "the red bike", "pct": 20, "floor": 50}]); self.assertIn("the red bike", t.lower()); self.assertIn("frame width", t)
        self.assertEqual(takes.closer_text([]), "")

    def test_the_prompt_never_passes_490_characters_and_keeps_the_extra_sentences_by_trimming_the_scene_text(self):
        base = "word " * 90; extra = " The subjects look exactly like those in reference image 1. Framed closer, from the chest up, so the faces are large."
        out = takes.fit_prompt(base.strip(), extra, "no text in image"); self.assertLessEqual(len(out), 490); self.assertIn("Framed closer", out); self.assertTrue(out.endswith("no text in image"))
        short = takes.fit_prompt("a short scene", "", "no text in image"); self.assertEqual(short, "a short scene, no text in image")

    def test_the_loop_uses_the_size_check_the_floors_from_the_config_and_the_fit(self):
        src = Path(takes.__file__).read_text(); i = src.index('checking = (cfg.get("pipeline")')
        for w in ("verify.check_size", "min_subject_pct_", "fit_prompt", "closer_text"): self.assertIn(w, src[i:i + 3500])


class Config(unittest.TestCase):
    def test_floors_and_the_switch_are_in_the_takes_section(self):
        t = CFG["takes"]; self.assertEqual((t["min_subject_pct_person"], t["min_subject_pct_animal"], t["min_subject_pct_object"]), (8, 8, 50)); self.assertTrue(t["subject_size_check"])


class Planner(unittest.TestCase):
    def test_the_planner_frames_a_photographed_subject_large_enough_to_keep_its_identity(self):
        low = takes.PLAN_ASK.lower()
        for w in ("reference photo is attached", "identity", "chest or waist", "half the frame width", "full body", "mid-stride", "close-up"): self.assertIn(w, low)
        for w in ("paris", "dog", "couple", "harry", "hogwarts", "stroll", "news", "race", "dance"): self.assertNotIn(w, low)


if __name__ == "__main__": unittest.main()
