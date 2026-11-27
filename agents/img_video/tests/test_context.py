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
        for word in ("news", "headline", "politic", "nvidia", "trump", "journal", "report"): self.assertNotIn(word, director.SHOT_ABOUT.lower())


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


DEFAULT_LINES = ["Things happened.", "Another matter arose later.", "Finally a closing thought arrived.", "Nobody expected the ending."]      # distinct: a repeated line is asked about once


def run(kind, narrated=True, video_on=True, shots=2, lines=None, needs_web=False, cfg=None):
    """Runs the director; the writer answers each shot with the next of `lines` (a list of (about, narration) tries per shot) and is sent back by the check. Returns (direction, number of writer calls, prompts)."""
    seen = []; base = make_fake(ONE, [["harry"]] * shots, seen); calls = []
    def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        if "ONE shot" in system:
            seen.append((system, user)); k = int(user.split("Now shot ")[1].split(" of")[0]); calls.append(k)
            for about, narration in (lines or {}).get(k, [("Things", DEFAULT_LINES[(k - 1) % 4])]):
                o = {"rules_applied": "r", "scene": dict(SCENE), "caption": "cap", "motion": "pan", "narration": narration}
                if about is not None: o["about"] = about
                err = check(o) if check else None
                err = check(o) if err and "too short" in err else err          # a too-short line is asked about once, then the answer stands
                if err is None: return o
            raise AssertionError(err)
        o = base(c, system, user, temperature, max_tokens, check, attempts)
        return dict(o, kind=kind) if "before anything is drawn. First" in system else o
    with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
        job = Job.create(d, {"query": "q", "count": shots, "aspect": "16:9", "video": video_on})
        job.write("plan.json", {"count": shots, "needs_web": needs_web, "research_questions": [], "tone": "t", "narrated": narrated}); job.write("research.json", [])
        director.direct(job, cfg or CFG, CAPS); return job.read("direction.json"), calls, [u for s, u in seen if "ONE shot" in s]       # only the shot prompts


class Flow(unittest.TestCase):
    def test_a_narrated_explainer_asks_for_the_subject_and_resends_a_line_that_leaves_it_out(self):
        dr, calls, prompts = run("explainer", lines={1: [("UN climate summit", "They walked out over fossil fuels."), ("UN climate summit", "The UN climate summit collapsed over fossil fuels.")], 2: [("Nvidia", "Nvidia lost a third of its value.")]})
        self.assertEqual([s["narration"] for s in dr["shots"]], ["The UN climate summit collapsed over fossil fuels.", "Nvidia lost a third of its value."]); self.assertEqual([s["about"] for s in dr["shots"]], ["UN climate summit", "Nvidia"])
        self.assertTrue(all('"about"' in p for p in prompts))

    def test_stories_moods_silent_videos_and_picture_sets_never_ask_for_it(self):
        for kind, narrated, video_on in (("story", True, True), ("mood", True, True), ("explainer", False, True), ("explainer", True, False)):
            dr, _, prompts = run(kind, narrated, video_on, lines={1: [(None, "They did it.")], 2: [(None, "Then they left.")]})
            self.assertTrue(all('"about"' not in p for p in prompts), (kind, narrated, video_on)); self.assertTrue(all("about" not in s for s in dr["shots"]))


class Gate(unittest.TestCase):
    def test_a_piece_built_from_researched_material_names_its_subject_whatever_kind_the_writer_calls_it(self):
        import copy; old = copy.deepcopy(CFG); old["director"]["take_quality"] = False          # the old director: every researched piece names its subject
        for kind in ("story", "mood", "explainer"):
            dr, _, prompts = run(kind, needs_web=True, lines={1: [("The summit", "The summit failed.")], 2: [("Nvidia", "Nvidia fell.")]}, cfg=old)
            self.assertTrue(all('"about"' in p for p in prompts), kind); self.assertTrue(all("about" in s for s in dr["shots"]), kind)

    def test_with_take_quality_a_researched_story_tells_its_story_and_explainers_still_name_their_subject(self):
        dr, _, prompts = run("story", needs_web=True, lines={1: [(None, "The game is afoot.")], 2: [(None, "And the trail leads east.")]})
        self.assertTrue(all('"about"' not in p for p in prompts))
        for kind in ("mood", "explainer"):
            dr, _, prompts = run(kind, needs_web=True, lines={1: [("The summit", "The summit failed.")], 2: [("Nvidia", "Nvidia fell.")]})
            self.assertTrue(all('"about"' in p for p in prompts), kind); self.assertTrue(all("about" in s for s in dr["shots"]), kind)

    def test_with_take_quality_the_subject_is_named_only_when_it_changes(self):
        dr, calls, _ = run("explainer", needs_web=True, lines={1: [("Eiffel Tower construction", "The Eiffel Tower took two years to build.")], 2: [("Eiffel Tower height", "Its height made it the tallest building for forty years.")]})
        self.assertEqual(calls, [1, 2])                                                          # the second line was accepted without naming the tower again

    def test_a_story_without_researched_material_is_untouched(self):
        dr, _, prompts = run("story", needs_web=False, lines={1: [(None, "They did it.")], 2: [(None, "Then they left.")]})
        self.assertTrue(all('"about"' not in p for p in prompts)); self.assertTrue(all("about" not in s for s in dr["shots"]))

    def test_an_explainer_without_research_still_names_its_subject_as_before(self):
        _, _, prompts = run("explainer", needs_web=False, lines={1: [("Light", "Light bends.")], 2: [("Rain", "Rain falls.")]}); self.assertTrue(all('"about"' in p for p in prompts))


class Switch(unittest.TestCase):
    def test_the_config_switch_turns_the_subject_check_off(self):
        cfg, _ = config.load(); self.assertIs(cfg["director"]["narration_subject"], True)
        off = __import__("copy").deepcopy(CFG); off["director"] = dict(off.get("director") or {}, narration_subject=False)
        with mock.patch.object(director, "CFG", off, create=True): pass
        seen = []; base = make_fake(ONE, [["harry"]] * 2, seen)
        def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
            if "ONE shot" in system:
                seen.append(user); o = {"rules_applied": "r", "scene": dict(SCENE), "caption": "cap", "motion": "pan", "narration": ["They did it.", "Then the sun set.", "Crowds gathered nearby.", "Nobody went home."][len(seen) % 4]}; assert check(o) is None or check(o) is None or check(o) is None; return o
            o = base(c, system, user, temperature, max_tokens, check, attempts); return dict(o, kind="explainer") if "before anything is drawn. First" in system else o
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 2, "needs_web": True, "research_questions": [], "tone": "t", "narrated": True}); job.write("research.json", [])
            director.direct(job, off, CAPS)
        self.assertTrue(seen and all('"about"' not in u for u in seen))


class Alternation(unittest.TestCase):
    def chk(self, prev, **kw): return director._shot_check(100, None, True, True, ["ben", "ana"], False, prev, **kw)

    def test_a_third_line_in_a_row_for_the_same_narrator_is_sent_back_once(self):
        c = self.chk(["ben", "ben"]); line = {**OK, "narration": "x", "speaker": "ben"}
        self.assertIn("another narrator", c(line)); self.assertIsNone(c(line))                      # once; then the answer stands

    def test_another_narrator_or_a_different_previous_pair_passes(self):
        self.assertIsNone(self.chk(["ben", "ben"])({**OK, "narration": "x", "speaker": "ana"})); self.assertIsNone(self.chk(["ben", "ana"])({**OK, "narration": "x", "speaker": "ben"})); self.assertIsNone(self.chk([])({**OK, "narration": "x", "speaker": "ben"}))
        self.assertIsNone(self.chk(["ben"])({**OK, "narration": "x", "speaker": "ben"}))             # only two in a row are allowed, a third is not

    def test_without_narrators_there_is_no_such_check(self):
        self.assertIsNone(director._shot_check(100, None, True, True, None, False, ["ben", "ben"])({**OK, "narration": "x"}))

    def test_in_the_director_the_run_of_one_narrator_is_broken(self):
        import copy
        from test_narrators import TWO_NARRATORS, cfg_with_refs
        calls = []
        def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
            if "before anything is drawn. First" in system:
                o = {"kind": "explainer", "intent": "i", "audience": "a", "characters": [], "rules": ["r"], "open_details": ["d"], "title": "T", "narration_voice": "a neutral narrator", "narrators": TWO_NARRATORS, "shot_list": [{"topic": f"t{i}", "purpose": "p", "characters": []} for i in range(1, 5)]}
                assert check(o) is None or check(o) is None or check(o) is None; return o
            if "ONE shot" in system:
                k = int(user.split("Now shot ")[1].split(" of")[0])
                for who in ("ben", "ana"):
                    calls.append((k, who)); o = {"rules_applied": "r", "scene": dict(SCENE), "caption": "cap", "motion": "pan", "narration": ["Nvidia fell.", "Nvidia rallied later.", "Nvidia gained market share.", "Analysts urged caution about Nvidia."][k - 1], "about": "Nvidia", "speaker": who, "emotion": "dry"}
                    if check(o) is None: return o
                    if check(o) is None: return o                                # a too-short line is asked about once, then the answer stands
                raise AssertionError("no answer passed")
            return make_fake([], [[]] * 4)(c, system, user, temperature, max_tokens, check, attempts)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
            job = Job.create(d, {"query": "q", "count": 4, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 4, "needs_web": True, "research_questions": [], "tone": "t", "narrated": True}); job.write("research.json", [])
            director.direct(job, cfg_with_refs(d), CAPS); seq = [s["speaker"] for s in job.read("direction.json")["shots"]]
        self.assertEqual(seq, ["ben", "ben", "ana", "ben"]); self.assertEqual(calls, [(1, "ben"), (2, "ben"), (3, "ben"), (3, "ana"), (4, "ben")])


if __name__ == "__main__":
    unittest.main()
