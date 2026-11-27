"""Every character the model writes (no photo) must come with the clothes they wear, and the clothes must survive the length limit: a character whose outfit was left out is dressed differently by the picture model in every shot."""
import copy
import hashlib
import tempfile
import unittest
from unittest import mock

from img_video import compose, config, director, llm
from img_video.jobs import Job
from test_director_cast import CAPS, CFG, ONE, make_fake

H = lambda s: hashlib.sha256(s.encode()).hexdigest()[:16]
AN = {"kind": "story", "intent": "i", "rules": [], "open_details": ["d"], "characters": [{"id": "m", "name": "Male Anchor", "origin": "invented", "role": "anchor", "main": True}], "shot_list": [{"characters": ["m"]}, {"characters": ["m"]}]}
STYLE = {"look": "photo", "palette": "warm", "lighting": "soft", "camera": "wide"}


def decide(answers, an=AN, cfg=CFG):
    """Runs the cast step with a writer that gives these cast entries, one answer per call (the check may send it back); returns (cast text of each character, the prompts it was sent, the number of calls)."""
    sent = []; queue = list(answers)
    def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        sent.append(user)
        while True:
            more = len(queue) > 1
            o = {"decisions": [{"detail": "d", "value": "v"}], "style": STYLE, "cast": queue.pop(0) if more else queue[0], "recurring": []}
            err = check(o) if check else None
            if err is None or not more: return o                       # the check sends the writer back while it has another answer to give
    with mock.patch.object(llm, "ask_json", fake):
        dec = director.decide(cfg, {"query": "q"}, {"tone": "t"}, an, [])
    return {c["id"]: c["appearance"] for c in dec["cast"]}, sent, len(sent)


class Prompts(unittest.TestCase):
    def test_the_cast_prompt_without_a_cast_is_unchanged(self):
        seen = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", make_fake([], [[], []], seen)):
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 2, "needs_web": False, "research_questions": [], "tone": "mysterious", "narrated": True}); job.write("research.json", [])
            director.direct(job, CFG, CAPS)
        decide = [u for s, u in seen if "fixing every open detail" in s][0]; self.assertIn(director.REALISM_DEFAULT, decide)          # take quality: realistic unless the request asks for another look
        self.assertIn(director.RECURRING_TQ, decide)
        self.assertEqual(H(decide.replace(director.REALISM_DEFAULT, "").replace(director.RECURRING_TQ, '"recurring": [fixed appearance of every object that appears in more than one shot; empty if none]')), "14250678382f4c3c")                # pinned before the outfit field existed

    def test_the_cast_prompt_with_a_cast_asks_for_the_outfit(self):
        _, sent, _ = decide([[{"id": "m", "appearance": "30s man, charcoal suit", "outfit": "charcoal suit"}]]); self.assertIn('"outfit"', sent[0])


class AskedOnce(unittest.TestCase):
    def test_a_missing_outfit_is_asked_for_once_and_the_second_answer_stands(self):
        got, _, calls = decide([[{"id": "m", "appearance": "Mid-30s male, slim build, short brown hair"}], [{"id": "m", "appearance": "Mid-30s male, slim build, short brown hair", "outfit": "grey t-shirt"}]])
        self.assertEqual(calls, 1); self.assertEqual(got["m"], "Mid-30s male, slim build, short brown hair, grey t-shirt")              # the writer is asked inside one call; the answer that has an outfit wins
        got, _, calls = decide([[{"id": "m", "appearance": "Mid-30s male, slim build"}]]); self.assertEqual(got["m"], "Mid-30s male, slim build")      # never asked twice: a writer that still gives none does not fail the job

    def test_an_outfit_that_is_in_the_appearance_changes_nothing(self):
        got, _, _ = decide([[{"id": "m", "appearance": "30s, short hair, charcoal suit, red tie", "outfit": "charcoal suit, red tie"}]]); self.assertEqual(got["m"], "30s, short hair, charcoal suit, red tie")


class Survives(unittest.TestCase):
    def test_the_outfit_is_added_when_the_appearance_left_it_out(self):
        got, _, _ = decide([[{"id": "m", "appearance": "Mid-30s male, slim build, short brown hair", "outfit": "grey t-shirt"}]]); self.assertEqual(got["m"], "Mid-30s male, slim build, short brown hair, grey t-shirt")

    def test_the_outfit_survives_the_length_limit_and_the_other_details_give_way(self):
        long = "Mid-30s female, athletic build, shoulder-length blonde hair, sharp jawline, pearl earrings, silver watch, wearing a navy blazer over a black top"
        cc = director.char_cap(CFG, AN); self.assertGreater(len(long), cc)
        got, _, _ = decide([[{"id": "m", "appearance": long, "outfit": "wearing a navy blazer over a black top"}]])
        self.assertLessEqual(len(got["m"]), cc); self.assertTrue(compose.words("wearing a navy blazer over a black top") <= compose.words(got["m"])); self.assertTrue(got["m"].startswith("Mid-30s female"))

    def test_the_old_cut_is_what_happens_when_there_is_no_outfit_field(self):
        long = "Mid-30s female, athletic build, shoulder-length blonde hair, sharp jawline, pearl earrings, silver watch, wearing a navy blazer over a black top"
        got, _, _ = decide([[{"id": "m", "appearance": long}]]); self.assertEqual(got["m"], compose.cut_items(long, director.char_cap(CFG, AN)))


if __name__ == "__main__":
    unittest.main()
