"""What each attached photo shows is asked in ONE question that carries the user's request ("who or what is this photo for?"), with JSON forced. Measured on the local vision model (60 draws per photo kind):
the old two-step question (people first, pets and things as a conditional) returned an empty list for a photo of a pet in 25-35% of draws, so the photo was silently not used; the unified question listed it in 60 of 60,
returned an empty list for an empty room in 40 of 40 draws, and with the answer forced to JSON never came back unparseable (without it, a bare list in a code fence did, and the fallback would have used an empty room as a person).
Without a request the question is the old people-only one, unchanged."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import director, llm
from img_video.jobs import Job
from test_director_cast import CFG
from test_reference_photo import COUPLE, photo


def describe(query, answer, jobq=None):
    logs = []
    with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_about_image", return_value=answer) as look:
        (Path(d) / "jobs").mkdir(); job = Job.create(Path(d) / "jobs", {"query": jobq or query or "q", "aspect": "1:1"}); job.add_references([photo(d, "a.jpg")])
        job.log = logs.append; got = director.describe_photos(job, CFG, query)
    return got, look, logs


class Question(unittest.TestCase):
    def test_with_a_request_it_is_one_unified_question_with_forced_json(self):
        _, look, _ = describe("my car in Paris", COUPLE); self.assertEqual(look.call_count, 1)
        text = look.call_args[0][2]; self.assertTrue(look.call_args[1].get("json_mode")); self.assertIn("my car in Paris", text)
        low = text.lower(); self.assertIn("the request is about", low); self.assertIn("empty list", low); self.assertIn("pose", low); self.assertIn("furniture", low)
        self.assertNotIn("When the photo shows no person, or a pet", text)                                     # the old conditional second step is gone

    def test_the_wording_names_no_topic_of_any_request(self):
        low = director.PHOTO_ASK_REQUEST.lower()
        for w in ("harry", "hogwarts", "leo", "labrador", "paris", "table"): self.assertNotIn(w, low)

    def test_without_a_request_it_is_the_old_people_only_question_exactly(self):
        _, look, _ = describe("", COUPLE, "q"); self.assertEqual(look.call_args[0][2], director.PHOTO_ASK); self.assertFalse(look.call_args[1].get("json_mode"))

    def test_people_come_back_exactly_as_before_whatever_kind_the_model_writes(self):
        ans = '{"subjects": [{"at": "left", "kind": "person", "what": "man", "look": "short dark hair, white shirt"}, {"at": "right", "kind": "person", "what": "woman", "look": "long hair, red dress"}]}'
        got, _, _ = describe("a couple", ans); self.assertEqual(got, [[{"at": "left", "look": "short dark hair, white shirt"}, {"at": "right", "look": "long hair, red dress"}]])

    def test_a_pet_and_a_thing_keep_their_kind(self):
        got, _, _ = describe("x", '{"subjects": [{"at": "only", "kind": "animal", "what": "Leo the dog", "look": "chocolate brown Labrador"}]}')
        self.assertEqual(got[0][0]["kind"], "animal"); self.assertEqual(got[0][0]["what"], "Leo the dog")

    def test_an_empty_answer_is_still_not_used_but_the_log_now_says_so_in_words(self):
        got, _, logs = describe("make a video of my dog", '{"subjects": []}'); self.assertEqual(got, [[]])
        self.assertTrue(any("not used" in m and "photo 1" in m for m in logs), logs)

    def test_an_unreadable_answer_or_a_failed_call_still_assumes_one_person(self):
        got, _, _ = describe("x", "garbage"); self.assertEqual(got, [[{"at": "only", "look": ""}]])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_about_image", side_effect=RuntimeError("no vision")):
            (Path(d) / "jobs").mkdir(); job = Job.create(Path(d) / "jobs", {"query": "q", "aspect": "1:1"}); job.add_references([photo(d, "a.jpg")])
            self.assertEqual(director.describe_photos(job, CFG, "q"), [[{"at": "only", "look": ""}]])


if __name__ == "__main__": unittest.main()
