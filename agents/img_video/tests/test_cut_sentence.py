import unittest

from img_video import filmset

LONG = ("Leo trots forward on the stone viaduct bridge with his mouth open in a happy pant, ears perked up attentively, facing slightly toward the camera to show his chocolate brown coat and joyful expression. "
        "Harry Potter walks beside him, one hand resting lightly on Leo's back, looking ahead toward the castle entrance with a relaxed smile, guiding their stroll across the bridge.")


class CutSentenceTests(unittest.TestCase):
    def test_text_within_the_limit_is_kept_whole_and_closed_with_a_full_stop(self):
        self.assertEqual(filmset.cut_sentence(LONG, 500), LONG); self.assertEqual(filmset.cut_sentence("two stand together", 50), "two stand together."); self.assertEqual(filmset.cut_sentence("", 50), "")

    def test_a_longer_text_is_cut_at_the_end_of_a_sentence_never_inside_one(self):
        c = filmset.cut_sentence(LONG, 250)
        self.assertTrue(c.endswith("joyful expression.")); self.assertNotIn("Harry", c); self.assertLessEqual(len(c), 250)

    def test_when_the_first_sentence_alone_is_too_long_it_is_cut_at_a_clause_and_closed(self):
        c = filmset.cut_sentence(LONG, 150)
        self.assertTrue(c.endswith("attentively.")); self.assertLessEqual(len(c), 151)

    def test_the_default_action_limit_lets_a_real_writer_answer_through_whole_and_what_follows_never_runs_on(self):
        self.assertGreaterEqual(filmset.ACTION_CHARS, 400)
        w = filmset.shot_spec({"place": "p"}, ["a"], LONG)["action"]; self.assertEqual(w, LONG)
        p = filmset.compose_prompt(["the place", "Leo"], ["Leo"], w, "medium", "photo")
        self.assertIn("the bridge. The top of every subject is fully inside the frame.", p)
        q = filmset.compose_prompt(["the place", "Leo"], ["Leo"], filmset.shot_spec({"place": "p"}, ["a"], "Leo waits")["action"], "medium", "photo"); self.assertIn("Leo waits. The top of every", q)


if __name__ == "__main__": unittest.main()
