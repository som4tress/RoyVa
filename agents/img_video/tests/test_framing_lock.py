"""A fixed set keeps ONE framing (HANDOFF B0.6k; job 20261129-171355: the anchor jumped in size and position at every dissolve because the planner varied wide/medium/close in a studio)."""
import unittest

from img_video import filmset
from test_filmset import DRAWN_CHAR, PHOTO_CHAR, run_director


def plan(framings, places=None, set_text="a studio with a desk"):
    return {"set": set_text, "shot_list": [{"place": (places or ["studio"] * len(framings))[i], "framing": f} for i, f in enumerate(framings)]}


class LockFramingTests(unittest.TestCase):
    def test_every_shot_of_a_fixed_set_takes_the_framing_most_of_them_had(self):
        an = plan(["wide", "medium", "medium", "close", "medium", "close", "medium"]); said = []
        self.assertEqual(filmset.lock_framing(an, 7, said.append), "medium"); self.assertEqual({s["framing"] for s in an["shot_list"]}, {"medium"}); self.assertIn("one framing (medium)", said[0])

    def test_a_tie_takes_the_framing_seen_first(self):
        an = plan(["close", "wide", "wide", "close"]); self.assertEqual(filmset.lock_framing(an, 4), "close")

    def test_a_piece_with_no_set_or_with_several_places_or_one_framing_already_is_left_alone(self):
        for an in (plan(["wide", "close"], set_text=""), plan(["wide", "close"], set_text="   "), plan(["wide", "close"], places=["a", "b"]), plan(["medium", "medium"])):
            before = [s["framing"] for s in an["shot_list"]]
            self.assertIsNone(filmset.lock_framing(an, 2)); self.assertEqual([s["framing"] for s in an["shot_list"]], before)

    def test_only_the_shots_that_get_made_are_looked_at_and_changed(self):
        an = plan(["medium", "medium", "wide", "close"]); self.assertEqual(filmset.lock_framing(an, 2), None)      # the first two already agree
        an = plan(["wide", "close", "medium"]); filmset.lock_framing(an, 2); self.assertEqual([s["framing"] for s in an["shot_list"]], ["wide", "wide", "medium"])

    def test_the_director_applies_it_after_the_plan_is_made(self):
        _, it, msgs = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus"], ["hus"], ["hus"]], framings=["wide", "medium", "close"], set_text="a news studio")
        self.assertEqual([x["film"]["framing"] for x in it["items"]], ["wide"] * 3)         # a three-way tie: the first one seen
        _, it2, _ = run_director([PHOTO_CHAR, DRAWN_CHAR], [["hus"], ["hus"], ["hus"]], framings=["wide", "medium", "close"])
        self.assertEqual([x["film"]["framing"] for x in it2["items"]], ["wide", "medium", "close"])      # no set: the planner's variety stands


if __name__ == "__main__": unittest.main()
