"""Bug 1 (HANDOFF B0.6e): a cast bigger than a shot can hold. The SCRIPT keeps to the limit; nothing is dropped silently later."""
import unittest
from unittest import mock

from img_video import config, director, filmset, llm

CFG, CAPS = config.load()
CAST = [{"id": i, "name": n, "role": "r", "appearance": f"{n} looks like {n}", "photo": False} for i, n in (("lion", "Leo the Lion"), ("fox", "Felix the Fox"), ("crow", "Cora the Crow"), ("mouse", "Milo the Mouse"))]


def run(shot_chars, writes, limit=2):
    """Runs director.shots for ONE shot. `writes` are the subject lines the writer returns in turn. Returns (the shot, the prompts the writer was sent, the log)."""
    cfg = CFG; prompts, said, it = [], [], iter(writes)
    def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        prompts.append(user)
        o = {"rules_applied": "r", "scene": {"subject": next(it), "setting": "a clearing", "colors": "green"}, "caption": "c", "motion": "m", "narration": "a line"}
        assert check is None or check(o) is None, check(o)
        return o
    an = {"intent": "i", "rules": [], "kind": "story", "place": "", "stated": [], "places": [{"id": "p", "name": "clearing"}], "shot_list": [{"topic": "t", "purpose": "p", "characters": shot_chars, "place": "p", "framing": "wide"}]}
    dec = {"decisions": [], "style": {"look": "photo", "palette": "warm", "lighting": "soft", "camera": "wide"}, "recurring": [], "cast": CAST}
    req = {"query": "q", "video": True}
    with mock.patch.object(llm, "ask_json", fake), mock.patch.object(filmset, "on", return_value=True):
        out = director.shots(cfg, CAPS, req, {"tone": "t", "narrated": False}, an, dec, [], 1, "", log=said.append)
    return out[0], prompts, said


class ShotLimitTests(unittest.TestCase):
    def test_a_plan_listing_more_than_the_limit_is_cut_with_a_log_line_and_the_writer_is_told_the_limit(self):
        sh, prompts, said = run(["lion", "fox", "crow"], ["Leo the Lion roars at Felix the Fox"])
        self.assertEqual(sh["film"]["who"], ["lion", "fox"]); self.assertEqual(sh["characters"], ["lion", "fox"])
        self.assertTrue(any("keeping" in s and "Cora the Crow" in s for s in said)); self.assertIn("at most 2 characters", prompts[0]); self.assertNotIn("Characters in this shot: Leo the Lion, Felix the Fox, Cora", prompts[0])

    def test_a_scene_naming_a_character_that_does_not_fit_is_written_again_without_them(self):
        sh, prompts, said = run(["lion", "fox"], ["Leo the Lion argues with Felix the Fox while Cora the Crow watches", "Leo the Lion argues with Felix the Fox"])
        self.assertEqual(len(prompts), 2); self.assertIn("Cora the Crow", prompts[1]); self.assertIn("write it again without them", prompts[1])
        self.assertEqual(sh["film"]["who"], ["lion", "fox"]); self.assertFalse(any("STILL" in s for s in said))

    def test_a_character_that_fits_is_still_added_as_before(self):
        sh, prompts, said = run(["lion"], ["Leo the Lion stares at Felix the Fox", "Leo the Lion stares at Felix the Fox"])
        self.assertEqual(sh["film"]["who"], ["lion", "fox"]); self.assertEqual(len(prompts), 2); self.assertNotIn("write it again without them", prompts[1])

    def test_a_writer_that_still_names_the_extra_is_logged_loudly_and_the_job_goes_on(self):
        sh, prompts, said = run(["lion", "fox"], ["Leo the Lion and Felix the Fox meet Cora the Crow"] * 3)
        self.assertEqual(sh["film"]["who"], ["lion", "fox"]); self.assertTrue(any("STILL names Cora the Crow" in s for s in said)); self.assertEqual(len(prompts), 3)      # asked twice, then the job goes on

    def test_a_writer_that_ignores_the_first_re_ask_but_obeys_the_second_ends_clean(self):
        sh, prompts, said = run(["lion", "fox"], ["Leo the Lion and Felix the Fox meet Cora the Crow", "Leo the Lion and Felix the Fox meet Cora the Crow", "Leo the Lion and Felix the Fox meet"])
        self.assertEqual(len(prompts), 3); self.assertFalse(any("STILL" in s for s in said)); self.assertEqual(sh["film"]["who"], ["lion", "fox"])

    def test_the_log_never_prints_an_empty_name_when_nobody_fits(self):
        _, _, said = run(["lion", "fox"], ["Leo the Lion and Felix the Fox meet Cora the Crow", "Leo the Lion and Felix the Fox meet"])
        self.assertTrue(any("without Cora the Crow" in s for s in said)); self.assertFalse(any("with  in" in s for s in said))


if __name__ == "__main__": unittest.main()
