"""The takes path sends reference photos the way the director path always did (the baseline where the owner's photos gave good faces): as FEW photos as cover everyone ("more made pictures worse: duplicated people"), and every photographed person is named
with where to find them ("Ann (left in reference image 1)"). Regression found 2026-11-25: the takes path sent the first TWO photos of the same two people, untagged."""
import unittest
from pathlib import Path

from img_video import takes
from test_director_cast import CAPS, CFG

COUPLE = [{"at": "left", "look": "dark hair, beard, white shirt"}, {"at": "right", "look": "long dark hair, red dress"}]
ONE = [{"at": "left", "look": "grey hoodie"}]
DOG = [{"kind": "animal", "what": "dog", "look": "chocolate Labrador"}]


class Choose(unittest.TestCase):
    def test_three_photos_of_the_same_two_people_send_one(self): self.assertEqual(takes.choose_photos([COUPLE, COUPLE, COUPLE]), [1])

    def test_the_photo_with_the_most_people_wins_and_a_tie_takes_the_first(self):
        self.assertEqual(takes.choose_photos([ONE, COUPLE, ONE]), [2]); self.assertEqual(takes.choose_photos([COUPLE, COUPLE]), [1])

    def test_a_photo_that_shows_no_one_is_never_chosen(self): self.assertEqual(takes.choose_photos([[], COUPLE]), [2]); self.assertEqual(takes.choose_photos([[], []]), [])

    def test_a_pet_and_a_person_each_get_their_best_photo_people_first(self):
        self.assertEqual(takes.choose_photos([DOG, COUPLE]), [2, 1]); self.assertEqual(takes.choose_photos([DOG, DOG, ONE]), [3, 1])

    def test_a_photo_with_a_person_and_a_pet_covers_both_alone(self): self.assertEqual(takes.choose_photos([ONE + DOG, ONE, DOG]), [1])

    def test_never_more_than_the_cap(self):
        three = [{"kind": "person", "at": "left", "look": "x"}, {"kind": "animal", "look": "y"}, {"kind": "object", "look": "z"}]
        self.assertLessEqual(len(takes.choose_photos([[three[0]], [three[1]], [three[2]]])), 2)


class Planner(unittest.TestCase):
    def refs(self): return [{"number": 1, "kind": "person", "what": "", "look": "person: x", "people": COUPLE}]

    def test_the_planner_is_given_each_persons_position_and_look_in_the_chosen_photo(self):
        t = takes.refs_clause(self.refs()); self.assertIn("reference image 1", t); self.assertIn("left: dark hair, beard, white shirt", t); self.assertIn("right: long dark hair, red dress", t)

    def test_the_planner_is_asked_to_name_each_photographed_subject_with_its_position(self):
        t = takes.refs_clause(self.refs()); self.assertIn("(left in reference image 1)", t); self.assertEqual(takes.refs_clause([]), "")

    def test_the_tag_wording_names_no_topic(self):
        low = takes.refs_clause(self.refs()).lower().replace("dark hair, beard, white shirt", "").replace("long dark hair, red dress", "")
        for w in ("paris", "harry", "hogwarts", "couple", "stroll", "news", "dance"): self.assertNotIn(w, low)

    def test_tagged_names_in_the_picture_text_select_the_photos(self):
        nums, text = takes.picture_refs("Man (left in reference image 1): white shirt. Woman (right in reference image 1): red dress", 1); self.assertEqual(nums, [1]); self.assertNotIn("look exactly", text)


class Wiring(unittest.TestCase):
    def test_run_chooses_photos_before_planning_and_sends_only_the_chosen_ones(self):
        src = Path(takes.__file__).read_text(); i = src.index("def run(job"); body = src[i:]
        self.assertIn("choose_photos(", body); self.assertLess(body.index("choose_photos("), body.index("p = plan(")); self.assertIn("refs_clause", src)

    def test_a_photographed_subject_gets_a_medium_shot_rule_that_overrides_the_wide_default(self):
        low = takes.PLAN_ASK.lower(); self.assertIn("medium shot", low); self.assertIn("overrides", low)


if __name__ == "__main__": unittest.main()
