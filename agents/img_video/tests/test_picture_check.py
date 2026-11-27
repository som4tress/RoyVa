"""A narrow check of the pictures that carry reference images (the only ones where the reference's own background leaks or a subject is swapped for a second figure): one question to the local vision model, "is this the expected place, and does each expected subject appear exactly once?";
a picture that fails is drawn again once with a new seed and the same words. Measured on 7 real runs: plain/indoor backdrop or a duplicated subject in about 1 of 10 pictures that carry a reference. Pictures without a reference, and everything when switched off, are untouched; a check that cannot be answered never fails or delays a job."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import comfy, llm, pipeline, verify
from img_video.jobs import Job
from test_director_cast import CAPS, CFG, ONE
from test_portraits import cfg_with, direct
from test_reference_photo import photo

EXP = {"place": "a cobbled Paris street by the river", "subjects": [{"name": "Leo", "look": "chocolate brown Labrador"}, {"name": "Maya", "look": "young woman in a red coat"}]}


def answer(place_ok=True, counts=None):
    return json.dumps({"place_ok": place_ok, "counts": counts if counts is not None else {"Leo": 1, "Maya": 1}})


def check(ans, exp=EXP):
    with mock.patch.object(llm, "ask_about_image", return_value=ans) as look: return verify.check_picture(CFG["llm"], b"png", exp), look


POSE = "Leo and Harry walking side by side, mid-stride, along a stone path"


def pose_answer(pose_ok): return json.dumps({"place_ok": True, "counts": {"Leo": 1, "Maya": 1}, "pose_ok": pose_ok})


class Pose(unittest.TestCase):
    """takes.py also asks whether everyone is in the pose the picture text gives (SVI anchors every clip to this picture: a dog drawn sitting glides along sitting). Only when the caller passes "pose": the director path's question is unchanged."""
    def test_without_a_pose_the_question_is_exactly_the_old_one(self):
        _, look = check(answer()); self.assertNotIn("pose", look.call_args[0][2].lower())

    def test_with_a_pose_the_question_carries_the_description_and_asks_for_pose_ok(self):
        _, look = check(pose_answer(True), {**EXP, "pose": POSE}); t = look.call_args[0][2]; self.assertIn(POSE, t); self.assertIn("pose_ok", t)

    def test_a_subject_who_sits_when_the_description_moves_them_fails_and_says_so(self):
        ok, problems = check(pose_answer(False), {**EXP, "pose": POSE})[0]; self.assertFalse(ok); self.assertTrue(any("pose" in p for p in problems), problems)

    def test_a_good_pose_passes_and_a_missing_answer_passes(self):
        self.assertEqual(check(pose_answer(True), {**EXP, "pose": POSE})[0], (True, [])); self.assertEqual(check(answer(), {**EXP, "pose": POSE})[0], (True, []))

    def test_an_implausible_size_next_to_another_subject_fails_too(self):
        a = json.dumps({"place_ok": True, "counts": {"Leo": 1, "Maya": 1}, "pose_ok": True, "size_ok": False})
        ok, problems = check(a, {**EXP, "pose": POSE})[0]; self.assertFalse(ok); self.assertTrue(any("size" in p for p in problems), problems)
        b = json.dumps({"place_ok": True, "counts": {"Leo": 1, "Maya": 1}, "pose_ok": True, "size_ok": True}); self.assertEqual(check(b, {**EXP, "pose": POSE})[0], (True, []))

    def test_the_question_asks_for_size_ok_only_with_a_pose(self):
        _, look = check(pose_answer(True), {**EXP, "pose": POSE}); self.assertIn("size_ok", look.call_args[0][2]); _, plain = check(answer()); self.assertNotIn("size_ok", plain.call_args[0][2])

    def test_the_pose_wording_names_no_topic(self):
        low = verify.POSE_ASK.lower()
        for w in ("paris", "dog", "harry", "hogwarts", "car", "news", "weather", "dance"): self.assertNotIn(w, low)


class Question(unittest.TestCase):
    def test_it_asks_one_json_question_with_the_place_and_each_subject(self):
        (ok, _), look = check(answer()); self.assertEqual(look.call_count, 1); self.assertTrue(look.call_args[1].get("json_mode")); t = look.call_args[0][2]
        self.assertIn("a cobbled Paris street by the river", t); self.assertIn("Leo", t); self.assertIn("chocolate brown Labrador", t); self.assertIn("Maya", t); self.assertIn("exactly once", t)

    def test_the_template_names_no_topic(self):
        low = verify.PICTURE_ASK.lower()
        for w in ("paris", "dog", "harry", "hogwarts", "car", "news", "weather"): self.assertNotIn(w, low)

    def test_a_good_picture_passes(self): self.assertEqual(check(answer())[0], (True, []))

    def test_a_wrong_place_fails_and_says_so(self):
        ok, problems = check(answer(place_ok=False))[0]; self.assertFalse(ok); self.assertTrue(any("place" in p and "Paris street" in p for p in problems), problems)

    def test_a_duplicated_or_missing_subject_fails_and_names_it(self):
        ok, problems = check(answer(counts={"Leo": 2, "Maya": 1}))[0]; self.assertFalse(ok); self.assertTrue(any("Leo" in p and "2" in p for p in problems), problems)
        ok, problems = check(answer(counts={"Leo": 1, "Maya": 0}))[0]; self.assertFalse(ok); self.assertTrue(any("Maya" in p for p in problems), problems)

    def test_an_answer_that_cannot_be_read_passes_the_picture(self):
        for bad in ("not json", "[]", '{"place_ok": "maybe"}', "{}", json.dumps({"place_ok": True, "counts": "two"})): self.assertEqual(check(bad)[0], (True, []), bad)

    def test_only_the_place_is_asked_when_no_subject_is_expected(self):
        (ok, _), look = check(json.dumps({"place_ok": True}), {"place": "a stone bridge"}); self.assertTrue(ok); self.assertNotIn("exactly once", look.call_args[0][2])
        self.assertEqual(check(json.dumps({"place_ok": False}), {"place": "a stone bridge"})[0][0], False)


class Director(unittest.TestCase):
    def test_a_shot_with_a_reference_carries_what_to_check(self):
        _, it, _ = direct(ONE, [["harry"], ["harry"]]); x = it["items"][0]; self.assertTrue(x.get("refs")); e = x["expect"]
        self.assertTrue(e["place"]); self.assertEqual([s["name"] for s in e["subjects"]], ["Harry"]); self.assertTrue(e["subjects"][0]["look"]); self.assertLessEqual(len(e["place"]), 160)

    def test_a_shot_without_a_reference_carries_nothing(self):
        _, it, _ = direct(ONE, [["harry"], ["harry"]], cfg_with(subject_portraits=False)); self.assertTrue(all("expect" not in x for x in it["items"]))

    def test_the_switch_turns_it_off_and_leaves_the_old_output(self):
        a = direct(ONE, [["harry"], ["harry"]])[1]; b = direct(ONE, [["harry"], ["harry"]], cfg_with(picture_check=False))[1]
        self.assertTrue(all("expect" not in x for x in b["items"])); self.assertEqual([{k: v for k, v in x.items() if k != "expect"} for x in a["items"]], b["items"])

    def test_the_message_to_the_picture_stage_carries_it_too(self):
        _, it, msgs = direct(ONE, [["harry"], ["harry"]]); shots = [m[1] for m in msgs if m[0] == "shot"]; self.assertEqual([s.get("expect") for s in shots], [x["expect"] for x in it["items"]])


class Stage(unittest.TestCase):
    def run_images(self, items, results, cfg=None, raises=None):
        """results: what verify.check_picture answers, one per call."""
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "jobs").mkdir(); job = Job.create(Path(d) / "jobs", {"query": "q", "count": len(items), "aspect": "1:1"}); job.add_references([photo(d, "a.jpg")])
            job.write("plan.json", {"count": len(items), "needs_web": False, "research_questions": [], "tone": "t"}); calls, logs = [], []; job.log = logs.append; asked = []
            def gen(base, c, prompt, w, h, seed, **kw): calls.append((prompt, seed, kw)); return b"PNG-" + str(len(calls)).encode(), 0.1
            def chk(c, png, expect):
                asked.append((png, expect))
                if raises: raise raises
                return results.pop(0)
            src = type("S", (), {"style": "STYLE", "portraits": [], "cleans": [], "items": lambda self: enumerate(items, 1)})()
            with mock.patch.object(comfy, "preflight"), mock.patch.object(comfy, "wait_until_free"), mock.patch.object(comfy, "generate_image", side_effect=gen), \
                 mock.patch.object(comfy, "upload", side_effect=lambda base, data, name: name), mock.patch.object(verify, "check_picture", side_effect=chk):
                pipeline._images(job, cfg or CFG, CAPS, src); rep = job.read("verify.json")
            return calls, asked, logs, rep

    ITEM = {"topic": "a", "caption": "c", "image_prompt": "s1", "refs": [1], "expect": EXP}

    def test_a_picture_that_passes_is_drawn_once(self):
        calls, asked, _, rep = self.run_images([self.ITEM], [(True, [])]); self.assertEqual((len(calls), len(asked)), (1, 1)); self.assertEqual(asked[0][1], EXP)

    def test_a_picture_that_fails_is_drawn_again_once_with_a_new_seed_and_the_same_words(self):
        calls, asked, logs, rep = self.run_images([self.ITEM], [(False, ["background does not fit the place"]), (True, [])])
        self.assertEqual(len(calls), 2); self.assertEqual(calls[0][0], calls[1][0]); self.assertNotEqual(calls[0][1], calls[1][1]); self.assertEqual(len(asked), 2)          # the redraw is checked too, for an honest record, but never drawn a third time
        self.assertTrue(any("redrawn" in m and "place" in m for m in logs), logs); self.assertEqual([t["ok"] for t in rep["1"]], [False, True])

    def test_a_redraw_that_fails_too_is_kept_and_recorded_as_failed(self):
        calls, asked, logs, rep = self.run_images([self.ITEM], [(False, ["x"]), (False, ["y"])]); self.assertEqual((len(calls), len(asked)), (2, 2)); self.assertFalse(rep["1"][-1]["ok"])

    def test_the_redraw_is_the_picture_kept(self):
        calls, asked, _, _ = self.run_images([self.ITEM], [(False, ["x"]), (True, [])]); self.assertEqual(calls[1][2]["refs"], calls[0][2]["refs"])

    def test_a_picture_without_a_reference_or_without_expect_is_never_checked(self):
        calls, asked, _, rep = self.run_images([{"topic": "a", "caption": "c", "image_prompt": "s"}, dict(self.ITEM, refs=None, expect=EXP), {"topic": "b", "caption": "c", "image_prompt": "s", "refs": [1]}], [])
        self.assertEqual((len(calls), len(asked)), (3, 0)); self.assertEqual(rep, {"1": [], "2": [], "3": []})

    def test_a_check_that_fails_to_run_accepts_the_picture(self):
        calls, asked, logs, _ = self.run_images([self.ITEM], [], raises=llm.LLMError("vision down")); self.assertEqual(len(calls), 1); self.assertTrue(any("check" in m and "skipped" in m for m in logs), logs)

    def test_the_switch_and_the_retry_count_are_honoured(self):
        off = copy.deepcopy(CFG); off["pipeline"] = dict(off["pipeline"], picture_check=False); calls, asked, _, _ = self.run_images([self.ITEM], [], off); self.assertEqual((len(calls), len(asked)), (1, 0))
        two = copy.deepcopy(CFG); two["pipeline"] = dict(two["pipeline"], picture_check_retries=2)
        calls, asked, _, _ = self.run_images([self.ITEM], [(False, ["x"]), (False, ["y"]), (False, ["z"])], two); self.assertEqual((len(calls), len(asked)), (3, 3))

    def test_the_old_full_check_when_enabled_is_left_alone(self):
        on = copy.deepcopy(CFG); on["verify"] = dict(on["verify"], enabled=True, retries=0)
        with mock.patch.object(verify, "check", return_value=(True, [])) as full:
            calls, asked, _, rep = self.run_images([self.ITEM], [], on)
        self.assertEqual(len(asked), 0); self.assertEqual(full.call_count, 1)



class EmptyPlace(unittest.TestCase):
    def test_a_place_picture_with_a_person_or_a_plain_background_fails(self):
        exp = {"place": "race track", "empty": True}
        (ok, pr), look = check(json.dumps({"place_ok": True, "counts": {}, "nobody": False, "full_scene": True}), exp); self.assertFalse(ok); self.assertIn("people or animals", pr[0]); self.assertIn('"nobody"', look.call_args[0][2])
        (ok, pr), _ = check(json.dumps({"place_ok": True, "counts": {}, "nobody": True, "full_scene": False}), exp); self.assertFalse(ok); self.assertIn("not a complete scene", pr[0])
        (ok, pr), _ = check(json.dumps({"place_ok": True, "counts": {}, "nobody": True, "full_scene": True}), exp); self.assertTrue(ok)
        (ok, pr), look = check(json.dumps({"place_ok": True, "counts": {"Leo": 1, "Maya": 1}, "nobody": False})); self.assertTrue(ok); self.assertNotIn('"nobody"', look.call_args[0][2])      # a shot is never asked


if __name__ == "__main__": unittest.main()
