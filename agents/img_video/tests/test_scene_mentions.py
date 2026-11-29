"""A character who shows up in a shot's scene must be IN that shot (their description and their reference picture come with it); otherwise the picture model invents them from nothing and the look changes."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import config, director, llm
from img_video.jobs import Job
from test_director_cast import CAPS, SCENE, make_fake
from test_portraits import cfg_with

ANCHORS = [{"id": "male_anchor", "name": "Male Anchor", "origin": "invented", "role": "anchor", "main": True}, {"id": "female_anchor", "name": "Female Anchor", "origin": "invented", "role": "anchor", "main": False}]
CAST = [{"id": "male_anchor", "name": "Male Anchor"}, {"id": "female_anchor", "name": "Female Anchor"}, {"id": "harry", "name": "Harry Potter"}, {"id": "the_husband", "name": "The Husband"}]


class Mentioned(unittest.TestCase):
    def test_a_cast_member_named_in_the_scene_but_not_in_the_shot_is_found(self):
        self.assertEqual(director.mentioned(CAST, ["male_anchor"], "Male anchor leans in; Female Anchor is visible in the background, smirking"), ["female_anchor"])

    def test_male_does_not_match_female_and_members_already_in_the_shot_are_not_repeated(self):
        self.assertEqual(director.mentioned(CAST, ["female_anchor"], "Female anchor rolls her eyes at the camera"), [])
        self.assertEqual(director.mentioned(CAST, ["male_anchor", "female_anchor"], "Male Anchor and Female Anchor sit side by side"), [])

    def test_a_leading_the_is_ignored_and_a_unique_first_name_is_enough(self):
        self.assertEqual(director.mentioned(CAST, [], "the husband kneels"), ["the_husband"])
        self.assertEqual(director.mentioned(CAST, ["the_husband"], "Harry watches from the doorway"), ["harry"])

    def test_nothing_is_found_when_nobody_is_named(self):
        self.assertEqual(director.mentioned(CAST, ["male_anchor"], "A glowing map of the world on the wall"), []); self.assertEqual(director.mentioned([], [], "anything"), [])

    def test_a_shared_first_name_is_not_a_match(self):
        cast = [{"id": "a", "name": "Anna Lee"}, {"id": "b", "name": "Anna Ray"}]
        self.assertEqual(director.mentioned(cast, [], "Anna waves"), [])

    def test_a_member_referred_to_by_what_TELLS_THEM_APART_is_found_however_it_is_written(self):
        """A writer names a character by what distinguishes them, not by their full name. With a cast of "Male News Anchor"
        and "Female News Anchor" it wrote "toward the female anchor": that carries neither the whole name ("news" is missing)
        nor a capitalised first token, so both older tests missed it, the anchor was never added to the shot, her picture was
        never connected - and she was INVENTED from the words, as a different woman in every shot. Measured on job
        20261129-083054: 6 of 6 one-subject shots named the absent anchor and every one of them returned nothing here."""
        cast = [{"id": "m", "name": "Male News Anchor"}, {"id": "f", "name": "Female News Anchor"}]
        self.assertEqual(director.mentioned(cast, ["m"], "The male anchor turns his head toward the female anchor"), ["f"])
        self.assertEqual(director.mentioned(cast, ["f"], "The female anchor faces slightly left toward the male anchor"), ["m"])
        self.assertEqual(director.mentioned(cast, ["m"], "The male anchor looks at the screen wall"), [])      # only himself: nobody is added

    def test_a_word_a_member_shares_with_a_PLACE_does_not_drag_them_in(self):
        """The distinguishing words must ALL be there. Matching a single first token without case would pull "Rose Tyler"
        into "a rose garden", so the first-token test stays case sensitive and the new one needs every word."""
        cast = [{"id": "rose", "name": "Rose Tyler"}, {"id": "leo", "name": "Leo"}]
        self.assertEqual(director.mentioned(cast, ["leo"], "Leo runs past a rose garden in bloom"), [])
        self.assertEqual(director.mentioned(cast, ["leo"], "Leo greets Rose at the gate"), ["rose"])           # actually named: still found


def run(subjects, shot_chars, cfg=None, portraits=True):
    """Runs the director with a writer whose scene subject for shot k is subjects[k-1]; returns (items, direction, the number of writer calls per shot)."""
    calls = []; base = make_fake(ANCHORS, shot_chars, appearance={"male_anchor": "40s, short dark hair, charcoal suit, red tie", "female_anchor": "30s, blonde ponytail, emerald green blazer"})
    def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        if "ONE shot" in system:
            k = int(user.split("Now shot ")[1].split(" of")[0]); calls.append(k)
            o = {"rules_applied": "r", "scene": dict(SCENE, subject=subjects[k - 1]), "caption": "cap", "motion": "pan", "narration": "line"}
            err = check(o) if check else None; err = check(o) if err and "repeats line" in err else err; assert err is None, err; return o
        return base(c, system, user, temperature, max_tokens, check, attempts)
    cfg = cfg or cfg_with(subject_portraits=portraits)
    with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
        (Path(d) / "jobs").mkdir(); job = Job.create(Path(d) / "jobs", {"query": "q", "count": len(shot_chars), "aspect": "16:9", "video": True})
        job.write("plan.json", {"count": len(shot_chars), "needs_web": False, "research_questions": [], "tone": "t", "narrated": True}); job.write("research.json", [])
        director.direct(job, cfg, CAPS); return job.read("items.json"), job.read("direction.json"), calls


class InTheShots(unittest.TestCase):
    SUBJ = ["Male Anchor and Female Anchor sit side by side", "Male Anchor leans in while Female Anchor is visible in the background", "Female Anchor rolls her eyes", "Male Anchor reads, Female Anchor smirks"]
    CH = [["male_anchor", "female_anchor"], ["male_anchor"], ["female_anchor"], ["male_anchor", "female_anchor"]]

    def test_a_shot_that_shows_the_other_anchor_gets_them_with_their_description_and_reference(self):
        it, dr, calls = run(self.SUBJ, self.CH)
        self.assertEqual(dr["shots"][1]["characters"], ["male_anchor", "female_anchor"]); self.assertEqual(sorted(it["items"][1]["refs"]), [1, 2])
        self.assertIn("emerald green blazer", it["items"][1]["image_prompt"])
        self.assertEqual(calls, [1, 2, 2, 3, 4])                                                        # the shot that named someone extra was written a second time, once; the others once

    def test_a_shot_that_shows_only_who_it_lists_is_untouched(self):
        it, dr, calls = run(self.SUBJ, self.CH)
        self.assertEqual(dr["shots"][2]["characters"], ["female_anchor"]); self.assertEqual(it["items"][2]["refs"], [2])

    def test_it_asks_again_at_most_once_even_if_the_second_answer_names_someone_else_too(self):
        _, _, calls = run(["Male Anchor with Female Anchor", "Male Anchor leans in while Female Anchor is visible"] * 2, [["male_anchor"]] * 4)
        self.assertEqual(calls.count(2), 2); self.assertEqual(max(calls.count(k) for k in set(calls)), 2)

    def test_it_also_applies_without_portraits_the_description_still_comes_with_the_character(self):
        it, dr, calls = run(self.SUBJ, self.CH, portraits=False)
        self.assertEqual(dr["shots"][1]["characters"], ["male_anchor", "female_anchor"]); self.assertIn("emerald green blazer", it["items"][1]["image_prompt"]); self.assertTrue(all("refs" not in x for x in it["items"]))


if __name__ == "__main__":
    unittest.main()
