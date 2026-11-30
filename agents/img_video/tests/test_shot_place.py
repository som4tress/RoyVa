"""The writer is told the shot's place and re-asked once if its scene names another place (HANDOFF B0.6i; job 20261129-153853: all 7 actions said "stone viaduct bridge" at five different plates)."""
import unittest
from unittest import mock

from img_video import config, director, filmset, llm

CFG, CAPS = config.load()
PLACES = [{"id": "entrance", "name": "Hogwarts Entrance Hall", "plate": "a stone gate"}, {"id": "viaduct", "name": "Viaduct Courtyard", "plate": "a courtyard"},
          {"id": "great", "name": "Great Hall Exterior", "plate": "a hall front"}, {"id": "tower", "name": "Astronomy Tower View", "plate": "a tower"}]
CAST = [{"id": "leo", "name": "Leo the Dog", "role": "r", "appearance": "a brown dog", "photo": False}]


def run(place, writes, places=PLACES):
    """director.shots for ONE shot at `place`. `writes` are the subject lines the writer returns in turn; each is run through the shot's own check, as llm.ask_json does, and a message from it asks for the next one."""
    prompts, msgs, said, it = [], [], [], iter(writes)
    def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        prompts.append(user)
        while True:
            o = {"rules_applied": "r", "scene": {"subject": next(it), "setting": "a clearing", "colors": "green"}, "caption": "c", "motion": "m", "narration": "a line"}
            m = check(o) if check else None
            if m is None: return o
            msgs.append(m)
    an = {"intent": "i", "rules": [], "kind": "story", "place": "", "stated": [], "places": places, "shot_list": [{"topic": "t", "purpose": "p", "characters": ["leo"], "place": place, "framing": "wide"}]}
    dec = {"decisions": [], "style": {"look": "photo", "palette": "warm", "lighting": "soft", "camera": "wide"}, "recurring": [], "cast": CAST}
    with mock.patch.object(llm, "ask_json", fake), mock.patch.object(filmset, "on", return_value=True):
        out = director.shots(CFG, CAPS, {"query": "q", "video": True}, {"tone": "t", "narrated": False}, an, dec, [], 1, "", log=said.append)
    return out[0], prompts, msgs, said


class PlaceClashTests(unittest.TestCase):
    def test_a_place_is_referred_to_by_the_words_that_tell_it_from_this_shots_own_place(self):
        self.assertEqual(filmset.place_clash(PLACES, "entrance", "Leo trots across the viaduct"), ["Viaduct Courtyard"])
        self.assertEqual(filmset.place_clash(PLACES, "entrance", "Leo waits in the great doorway"), ["Great Hall Exterior"])
        self.assertEqual(filmset.place_clash(PLACES, "great", "Leo waits in the hall"), [])          # "hall" is in both names: it proves nothing
        hall = [{"id": "stairs", "name": "Moving Staircases", "plate": "a stone hallway with staircases"}, {"id": "gh", "name": "Great Hall Interior", "plate": "a vast dining hall"}]
        self.assertEqual(filmset.place_clash(hall, "stairs", "Leo steps forward into the hallway"), [])          # the shot's own plate says "hallway"
        self.assertEqual(filmset.place_clash(hall, "stairs", "Leo steps into the great dining hall"), ["Great Hall Interior"])
        self.assertEqual(filmset.place_clash(PLACES, "entrance", "Leo trots forward, happy"), []); self.assertEqual(filmset.place_clash(PLACES, "nowhere", "the viaduct"), []); self.assertEqual(filmset.place_clash([], "x", "viaduct"), [])


class ShotPlaceTests(unittest.TestCase):
    def test_the_writer_is_told_the_place_the_planner_gave_the_shot(self):
        sh, prompts, msgs, said = run("entrance", ["Leo trots forward with a happy pant."])
        self.assertIn("This shot happens in Hogwarts Entrance Hall", prompts[0]); self.assertEqual(msgs, []); self.assertEqual(sh["film"]["place"], "entrance")

    def test_a_scene_naming_another_place_is_asked_again_once_and_the_second_answer_is_used(self):
        sh, prompts, msgs, said = run("entrance", ["Leo trots across the stone viaduct bridge.", "Leo trots forward with a happy pant."])
        self.assertEqual(len(msgs), 1); self.assertIn("Viaduct Courtyard", msgs[0]); self.assertIn("Hogwarts Entrance Hall", msgs[0])
        self.assertEqual(sh["scene"]["subject"], "Leo trots forward with a happy pant."); self.assertFalse(any("STILL" in s for s in said))

    def test_a_writer_that_names_the_other_place_again_is_not_failed_over_it_but_it_is_logged(self):
        sh, prompts, msgs, said = run("entrance", ["Leo trots across the viaduct.", "Leo trots across the viaduct again."])
        self.assertEqual(len(msgs), 1); self.assertEqual(sh["scene"]["subject"], "Leo trots across the viaduct again.")
        self.assertTrue(any("STILL names Viaduct Courtyard" in s and "Hogwarts Entrance Hall" in s for s in said))

    def test_a_shot_at_the_place_it_names_is_left_alone_and_a_piece_without_places_is_unchanged(self):
        sh, prompts, msgs, said = run("viaduct", ["Leo trots across the viaduct."]); self.assertEqual(msgs, [])
        sh2, prompts2, msgs2, _ = run("entrance", ["Leo trots across the viaduct."], places=[]); self.assertNotIn("This shot happens in", prompts2[0]); self.assertEqual(msgs2, [])


if __name__ == "__main__": unittest.main()
