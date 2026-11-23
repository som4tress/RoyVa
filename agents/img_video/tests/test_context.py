"""A narration line must name what it is about, so that someone who has seen nothing else can follow it. The writer commits to a `subject` (the country, organization, product, event or thing, as a headline would name it) BEFORE the narration, and the code checks that the line contains words of that subject
(asked once, never failing a job). The narration is only the words to be spoken: no speaker labels. Applies only to fact-based pieces (kind "explainer") that are narrated; stories, silent videos and picture sets are untouched. Generic: no topic, outlet or household anywhere."""
import re
import tempfile
import unittest
from unittest import mock

from img_video import config, director, llm
from img_video.jobs import Job
from test_director_cast import CAPS, CFG, SCENE, ONE, make_fake

OK = {"scene": dict(SCENE), "caption": "c", "motion": "m"}


class Format(unittest.TestCase):
    def test_the_default_format_is_untouched_and_about_comes_before_the_narration(self):
        self.assertEqual(director.shot_format(True, True), director.SHOT_FORMAT)
        f = director.shot_format(True, True, None, None, False, True)
        self.assertIn('"about"', f); self.assertLess(f.index('"about"'), f.index('"narration"')); self.assertTrue(f.startswith(director.SHOT_FORMAT[:director.SHOT_FORMAT.index(', "narration"')]))
        self.assertNotIn('"about"', director.shot_format(True, False, None, None, False, True))            # a silent video has no narration to check

    def test_the_wording_is_generic(self):
        for word in ("news", "headline of", "politic", "nvidia", "trump"): self.assertNotIn(word, director.SHOT_ABOUT.lower().replace("as a headline would name it", ""))


class Check(unittest.TestCase):
    def chk(self, **kw): return director._shot_check(100, None, True, True, None, True, **kw)

    def test_a_line_that_does_not_name_its_subject_is_sent_back_once_then_stands(self):
        c = self.chk(); line = {**OK, "about": "UN climate summit", "narration": "They walked out over fossil fuels."}
        self.assertIn("UN climate summit", c(line)); self.assertIsNone(c(line))                    # once; the second answer stands

    def test_a_line_that_names_it_passes(self):
        c = self.chk(); self.assertIsNone(c({**OK, "about": "UN climate summit", "narration": "The UN climate summit collapsed again."}))
        self.assertIsNone(self.chk()({**OK, "about": "Nvidia", "narration": "nvidia loses a third of its value."}))

    def test_a_missing_subject_is_asked_for_once(self):
        c = self.chk(); self.assertIn("about", c({**OK, "narration": "Anything."})); self.assertIsNone(c({**OK, "narration": "Anything."}))

    def test_speaker_labels_in_the_spoken_text_are_sent_back_once(self):
        c = director._shot_check(100, None, True, True, ["male", "female"], True); line = {**OK, "about": "Nvidia", "narration": "Male: Nvidia loses a third. Female: Ouch.", "speaker": "male"}
        self.assertIn("label", c(line)); self.assertIsNone(c(line))
        ok = {**OK, "about": "Nvidia", "narration": "Nvidia loses a third of its value.", "speaker": "male"}; self.assertIsNone(director._shot_check(100, None, True, True, ["male", "female"], True)(ok))

    def test_without_about_the_check_is_the_old_one(self):
        self.assertIsNone(director._shot_check(100)({**OK, "narration": "They did it."})); self.assertIsNone(director._shot_check(100, None, True, True, None, False)({**OK, "narration": "They did it."}))


def run(kind, narrated=True, video_on=True, shots=2, lines=None):
    """Runs the director; the writer answers each shot with the next of `lines` (a list of (about, narration) tries per shot) and is sent back by the check. Returns (direction, number of writer calls, prompts)."""
    seen = []; base = make_fake(ONE, [["harry"]] * shots, seen); calls = []
    def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        if "ONE shot" in system:
            seen.append((system, user)); k = int(user.split("Now shot ")[1].split(" of")[0]); calls.append(k)
            for about, narration in (lines or {}).get(k, [("Things", "Things happened.")]):
                o = {"rules_applied": "r", "scene": dict(SCENE), "caption": "cap", "motion": "pan", "narration": narration}
                if about is not None: o["about"] = about
                err = check(o) if check else None
                if err is None: return o
            raise AssertionError(err)
        o = base(c, system, user, temperature, max_tokens, check, attempts)
        return dict(o, kind=kind) if "before anything is drawn. First" in system else o
    with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
        job = Job.create(d, {"query": "q", "count": shots, "aspect": "16:9", "video": video_on})
        job.write("plan.json", {"count": shots, "needs_web": False, "research_questions": [], "tone": "t", "narrated": narrated}); job.write("research.json", [])
        director.direct(job, CFG, CAPS); return job.read("direction.json"), calls, [u for s, u in seen if "ONE shot" in s]       # only the shot prompts


class Flow(unittest.TestCase):
    def test_a_narrated_explainer_asks_for_the_subject_and_resends_a_line_that_leaves_it_out(self):
        dr, calls, prompts = run("explainer", lines={1: [("UN climate summit", "They walked out over fossil fuels."), ("UN climate summit", "The UN climate summit collapsed over fossil fuels.")], 2: [("Nvidia", "Nvidia lost a third of its value.")]})
        self.assertEqual([s["narration"] for s in dr["shots"]], ["The UN climate summit collapsed over fossil fuels.", "Nvidia lost a third of its value."]); self.assertEqual([s["about"] for s in dr["shots"]], ["UN climate summit", "Nvidia"])
        self.assertTrue(all('"about"' in p for p in prompts))

    def test_stories_moods_silent_videos_and_picture_sets_never_ask_for_it(self):
        for kind, narrated, video_on in (("story", True, True), ("mood", True, True), ("explainer", False, True), ("explainer", True, False)):
            dr, _, prompts = run(kind, narrated, video_on, lines={1: [(None, "They did it.")], 2: [(None, "They did it.")]})
            self.assertTrue(all('"about"' not in p for p in prompts), (kind, narrated, video_on)); self.assertTrue(all("about" not in s for s in dr["shots"]))


if __name__ == "__main__":
    unittest.main()
