"""The planner decides whether the web is needed. Its rule must cover facts that change with time or place (conditions, prices, scores, schedules, news), not only the word 'current events', and must stay a rule about KINDS of facts:
no place, person or topic is named in it. Old requests that need no lookup (a story, an explanation of how something works) must keep needs_web false (checked on the local model in the HANDOFF)."""
import tempfile
import unittest
from unittest import mock

from img_video import config, llm, pipeline
from img_video.jobs import Job

CFG, CAPS = config.load()


def planner_prompt(query):
    seen = []
    def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        seen.append(user); o = {"count": 6, "needs_web": False, "research_questions": [], "tone": "t", "visual_style": "s", "narrated": True, "seconds": 30}; return o
    with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
        job = Job.create(d, {"query": query, "aspect": "16:9", "video": True, "seconds": 30}); pipeline.plan(job, CFG, CAPS)
    return seen[0]


class PlannerRule(unittest.TestCase):
    def test_the_rule_covers_facts_that_change_with_time_or_place(self):
        t = planner_prompt("anything").lower()
        for w in ("change", "time", "place"): self.assertIn(w, t)
        for kind in ("weather", "prices", "scores", "schedules", "news"): self.assertIn(kind, t)

    def test_the_rule_names_no_place_person_or_topic(self):
        t = planner_prompt("anything").lower()
        for w in ("milpitas", "san jose", "paris", "nvidia", "cupertino", "forecaster"): self.assertNotIn(w, t)

    def test_a_request_that_needs_no_lookup_is_still_told_so(self):
        t = planner_prompt("anything"); self.assertIn("otherwise false", t); self.assertIn("never for creative work", t)

    def test_the_stage_version_moved_so_old_plans_are_not_reused(self): self.assertGreaterEqual(pipeline.V["plan"], 8)


def plan_with(first, second, narrated=True, video=True):
    """Runs pipeline.plan with scripted answers: the first call is the plan, an optional second is the focused lookup check. Returns (plan, user prompts asked)."""
    calls = []
    def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        calls.append(user); o = dict(first if len(calls) == 1 else second)
        err = check(o) if check else None; assert err is None, err; return o
    base = {"count": 6, "needs_web": False, "research_questions": [], "tone": "t", "visual_style": "s", "narrated": narrated, "seconds": 30}
    with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
        job = Job.create(d, {"query": "q", "aspect": "16:9", "video": video, **({"seconds": 30} if video else {})}); pipeline.plan(job, CFG, CAPS); return job.read("plan.json"), calls


class FocusedCheck(unittest.TestCase):
    BASE = {"count": 6, "needs_web": False, "research_questions": [], "tone": "t", "visual_style": "s", "narrated": True, "seconds": 30}
    YES = {"needs_lookup": True, "research_questions": ["Give the facts, with today's date."]}

    def test_a_narrated_video_the_planner_called_closed_is_asked_once_more(self):
        p, calls = plan_with(self.BASE, self.YES); self.assertEqual(len(calls), 2); self.assertTrue(p["needs_web"]); self.assertEqual(p["research_questions"], self.YES["research_questions"])

    def test_the_second_question_is_about_information_the_model_does_not_have_and_names_no_topic(self):
        _, calls = plan_with(dict(self.BASE), self.YES); t = calls[1].lower()
        self.assertIn("do not have", t)
        for w in ("milpitas", "weather", "forecaster", "paris", "nvidia"): self.assertNotIn(w, t)

    def test_a_no_stays_no(self):
        p, calls = plan_with(self.BASE, {"needs_lookup": False, "research_questions": []}); self.assertEqual(len(calls), 2); self.assertFalse(p["needs_web"]); self.assertEqual(p["research_questions"], [])

    def test_when_the_planner_already_said_web_there_is_no_second_question(self):
        p, calls = plan_with(dict(self.BASE, needs_web=True, research_questions=["q"]), self.YES); self.assertEqual(len(calls), 1); self.assertEqual(p["research_questions"], ["q"])

    def test_a_silent_video_and_a_picture_set_are_not_asked(self):
        _, c1 = plan_with(dict(self.BASE, narrated=False), self.YES, narrated=False); _, c2 = plan_with(self.BASE, self.YES, video=False)
        self.assertEqual((len(c1), len(c2)), (1, 1))

    def test_a_yes_without_questions_is_ignored_not_an_error(self):
        def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
            if "needs_lookup" not in user: return dict(self.BASE)
            err = check({"needs_lookup": True, "research_questions": []}); self.assertIn("research_questions", err); raise llm.LLMError(err)      # the real call asks again, then gives up with this error
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
            job = Job.create(d, {"query": "q", "aspect": "16:9", "video": True, "seconds": 30}); pipeline.plan(job, CFG, CAPS); self.assertFalse(job.read("plan.json")["needs_web"])

    def test_a_failing_second_call_never_fails_the_job(self):
        n = []
        def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
            n.append(1)
            if len(n) == 2: raise llm.LLMError("boom")
            return dict(self.BASE)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
            job = Job.create(d, {"query": "q", "aspect": "16:9", "video": True, "seconds": 30}); pipeline.plan(job, CFG, CAPS); self.assertFalse(job.read("plan.json")["needs_web"])


if __name__ == "__main__": unittest.main()
