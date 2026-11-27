"""The camera view of each shot decides whether the portrait reference is used: a reference carries its own angle ("from behind" came out as a front view with a front reference), so only shots with a FRONT view get the portraits; side, rear and other views (aerial, cockpit) are drawn from the scene and the words, as before portraits existed. A user's own photos are never gated."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import config, director, llm
from img_video.jobs import Job
from test_baseline_single_voice import H
from test_director_cast import CAPS, CFG, ONE, SCENE, TWO, make_fake
from test_portraits import PORTRAIT_CLAUSE, cfg_with, direct, neutral_scenes
from test_reference_photo import COUPLE


def views_fake(chars, shots, views, **kw):
    """A shot writer that also gives the `view` of each shot (views[k-1]); None = it leaves the field out."""
    base = make_fake(chars, shots, **kw)
    def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        if "ONE shot" in system:
            k = int(user.split("Now shot ")[1].split(" of")[0]); o = {"rules_applied": "r", "scene": {"subject": "Two figures stand in a corridor", "setting": "stone corridor", "colors": "warm orange"}, "caption": "cap", "motion": "pan", "narration": "line"}
            if views[k - 1] is not None: o["view"] = views[k - 1]
            err = check(o) if check else None; err = check(o) if err and ("repeats line" in err or "too short" in err) else err; err = check(o) if err and ("repeats line" in err or "too short" in err) else err; assert err is None, err; return o
        return base(c, system, user, temperature, max_tokens, check, attempts)
    return fake


class Format(unittest.TestCase):
    def test_the_default_shot_format_is_untouched_and_views_are_added_only_when_asked(self):
        self.assertEqual(director.shot_format(True, True), director.SHOT_FORMAT); self.assertEqual(director.shot_format(True, True, None, None, False), director.SHOT_FORMAT)
        f = director.shot_format(True, True, None, None, True); self.assertTrue(f.startswith(director.SHOT_FORMAT[:-1])); self.assertIn('"view"', f)
        for v in ("front", "side", "rear", "other"): self.assertIn(v, f)

    def test_a_job_without_portraits_never_asks_for_a_view(self):
        seen = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", make_fake(ONE, [["harry"], ["harry"]], seen)):
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 2, "needs_web": False, "research_questions": [], "tone": "t", "narrated": True}); job.write("research.json", [])
            director.direct(job, CFG, CAPS)                                   # CFG of test_director_cast: portraits off
        self.assertTrue(all('"view"' not in u for s, u in seen if "ONE shot" in s))


class Gating(unittest.TestCase):
    CH = [["harry", "ginny"]] * 5
    VIEWS = ["front", "rear", "side", "other", None]

    def run_views(self, views, cfg=None, chars=TWO, shots=None, **kw):
        shots = shots or self.CH
        return direct(chars, shots, cfg or cfg_with(portrait_layout="sheet"), llm_fn=views_fake(chars, shots, views), **kw)

    def test_only_front_shots_keep_the_portrait_reference(self):
        dr, it, _ = self.run_views(self.VIEWS)
        self.assertEqual([x.get("refs") for x in it["items"]], [[1], None, None, None, [1]])                   # front keeps it; rear, side, other lose it; a missing view counts as front
        self.assertEqual([s.get("view") for s in dr["shots"]], ["front", "rear", "side", "other", "front"])

    def test_a_gated_shot_has_no_reference_words_but_keeps_the_subjects_description(self):
        _, it, _ = self.run_views(self.VIEWS); p = it["items"][1]["image_prompt"]
        self.assertNotIn("reference image", p); self.assertNotIn(PORTRAIT_CLAUSE, p); self.assertIn("Harry:", p); self.assertIn("Ginny:", p)
        q = it["items"][0]["image_prompt"]; self.assertIn("reference image 1", q); self.assertIn(PORTRAIT_CLAUSE, q)

    def test_an_unknown_view_counts_as_front(self):
        dr, it, _ = self.run_views(["upside down", "FRONT", "Rear", "  side ", ""])
        self.assertEqual([x.get("refs") for x in it["items"]], [[1], [1], None, None, [1]]); self.assertEqual([s["view"] for s in dr["shots"]], ["front", "front", "rear", "side", "front"])

    def test_separate_layout_is_gated_the_same_way(self):
        _, it, _ = self.run_views(self.VIEWS, cfg_with(portrait_layout="separate"))
        self.assertEqual([x.get("refs") for x in it["items"]], [[1, 2], None, None, None, [1, 2]])

    def test_a_users_photo_is_never_gated_only_the_portraits_go(self):
        chars = [{"id": "hus", "name": "Husband", "origin": "named", "role": "lead", "main": True, "in": ["1.1"]}, {"id": "w", "name": "Waiter", "origin": "invented", "role": "w"}]
        shots = [["hus", "w"]] * 4
        dr, it, msgs = direct(chars, shots, cfg_with(portrait_layout="sheet"), photos=[COUPLE], llm_fn=views_fake(chars, shots, ["front", "rear", "side", "front"]))
        self.assertEqual([sorted(x["refs"]) for x in it["items"]], [[1, 2], [1], [1], [1, 2]])                   # photo 1 always; the waiter's portrait (2) only on front shots
        self.assertIn("reference image", it["items"][1]["image_prompt"]); self.assertNotIn(PORTRAIT_CLAUSE, it["items"][1]["image_prompt"])

    def test_the_view_is_kept_in_the_shot_output_only_with_portraits(self):
        dr, _, _ = self.run_views(self.VIEWS); self.assertTrue(all("view" in s for s in dr["shots"]))
        dr2, _, _ = direct(ONE, [["harry"], ["harry"]], cfg_with(subject_portraits=False), llm_fn=views_fake(ONE, [["harry"], ["harry"]], ["rear", "rear"])); self.assertTrue(all("view" not in s for s in dr2["shots"]))


if __name__ == "__main__":
    unittest.main()
