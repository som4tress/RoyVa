"""The length of a narration line is sized to the voice that will say it: the reference voices are slower than the default voice the old estimate (18.2 chars/s) was measured on, and lines sized for the default voice ran past their clips (cut lines, clips slowed to the maximum, videos over their length).
The default voice's budget is exactly what it was."""
import copy
import tempfile
import unittest
from unittest import mock

from img_video import config, director, llm, video
from img_video.jobs import Job
from test_director_cast import CAPS, CFG, SCENE, ONE, make_fake
import copy as _copy
OLD = _copy.deepcopy(CFG); OLD.setdefault("director", {})["take_quality"] = False      # these tests pin the old director ([director] take_quality off)

from test_narrators import TWO_NARRATORS, cfg_with_refs


class Budget(unittest.TestCase):
    def test_the_default_voice_budget_is_unchanged(self):
        v, p = CAPS["video"], CAPS["padding"]
        want = int(((v["frames"] / v["wan_fps"]) * v["max_slow"] - p["lead_seconds"] - p["tail_seconds"]) * config.cap(CAPS, "tts_chars_per_second"))
        self.assertEqual(video.narration_budget(CAPS), want); self.assertEqual(video.narration_budget(CAPS, None), want); self.assertEqual(video.narration_budget(CAPS, []), want); self.assertEqual(video.narration_budget(CAPS, ["robot"]), want)

    def test_a_reference_voice_gets_the_budget_of_its_measured_speed(self):
        rates = CAPS["tts_chars_per_second_voices"]; self.assertTrue(rates["female"]["value"] < config.cap(CAPS, "tts_chars_per_second") and rates["male"]["value"] < config.cap(CAPS, "tts_chars_per_second"))
        base = video.narration_budget(CAPS); fem, mal = video.narration_budget(CAPS, ["female"]), video.narration_budget(CAPS, ["male"])
        self.assertLess(fem, base); self.assertLess(mal, base)
        self.assertAlmostEqual(fem / base, rates["female"]["value"] / config.cap(CAPS, "tts_chars_per_second"), delta=0.03)

    def test_with_several_voices_the_slowest_sets_the_budget(self):
        self.assertEqual(video.narration_budget(CAPS, ["male", "female"]), min(video.narration_budget(CAPS, ["male"]), video.narration_budget(CAPS, ["female"])))


class InTheDirector(unittest.TestCase):
    def budgets(self, narrators, cfg):
        seen = []
        def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
            if "before anything is drawn. First" in system:
                o = {"kind": "story", "intent": "i", "audience": "a", "characters": [], "rules": ["r"], "open_details": ["d"], "title": "T", "narration_voice": "a neutral narrator", "narrators": narrators, "shot_list": [{"topic": "t1", "purpose": "p", "characters": []}]}
                assert check(o) is None or check(o) is None or check(o) is None; return o
            if "ONE shot" in system:
                seen.append(user); o = {"rules_applied": "r", "scene": dict(SCENE), "caption": "cap", "motion": "pan", "narration": "short"}
                if len(narrators) >= 2: o.update(speaker=narrators[0]["id"], emotion="dry")
                errs = [check(o) for _ in range(3)]; assert None in errs, errs; return o            # a too-short line is asked about once, then the answer stands
            return make_fake([], [[]])(c, system, user, temperature, max_tokens, check, attempts)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
            job = Job.create(d, {"query": "q", "count": 1, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 1, "needs_web": False, "research_questions": [], "tone": "t", "narrated": True}); job.write("research.json", [])
            director.direct(job, cfg(d), CAPS)
        import re
        return int(re.search(r"at most (\d+) characters", seen[0]).group(1))

    def test_the_shot_prompt_carries_the_budget_of_the_voice(self):
        default = self.budgets([], lambda d: OLD)
        female = self.budgets([{"id": "ana", "label": "Ana", "gender": "female"}], cfg_with_refs)
        both = self.budgets(TWO_NARRATORS, cfg_with_refs)
        self.assertEqual(default, video.narration_budget(CAPS)); self.assertEqual(female, video.narration_budget(CAPS, ["female"], stitched=True)); self.assertEqual(both, video.narration_budget(CAPS, ["male", "female"], stitched=True)); self.assertLess(female, default)       # the default config (take quality): clips are never slowed, so only the voice speed-up gives room


if __name__ == "__main__":
    unittest.main()
