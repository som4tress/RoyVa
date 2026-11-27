"""[director] take_quality: the storyline - the whole piece written once; every shot is written from its own entry and the one before, holds only who the storyline puts in frame, and is checked against it."""
import copy
import tempfile
import unittest
from unittest import mock

from img_video import director, llm
from img_video.jobs import Job

from test_director_cast import CAPS, CFG, TWO, make_fake

STORY = {"places": [{"id": "track", "name": "race track", "layout": "dirt track left to right, oak halfway on the far side, finish posts at the right end"}],
         "shots": [{"place": "track", "what": "Harry dashes ahead.", "state": "Harry near the oak facing right; Ginny at the start.", "characters": ["harry", "ginny"], "change": "", "camera": "side view", "size": "wide", "background": "the oak halfway, the finish far right"},
                   {"place": "track", "what": "Harry sleeps under the oak.", "state": "Harry asleep under the oak, alone in frame.", "characters": ["harry"], "change": "the action", "camera": "side view", "size": "medium", "background": "the oak trunk, the finish far right"}]}


def run(story=STORY, cfg=CFG):
    seen = []; base = make_fake(TWO, [["harry", "ginny"], ["harry", "ginny"]], seen)
    def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        if "storyline and continuity" in system:
            seen.append((system, user))
            if story is None: raise llm.LLMError("no answer")
            assert check is None or check(story) is None; return copy.deepcopy(story)
        return base(c, system, user, temperature, max_tokens, check, attempts)
    with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
        job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 2, "needs_web": False, "research_questions": [], "tone": "t", "narrated": False}); job.write("research.json", [])
        director.direct(job, cfg, CAPS); return job.read("direction.json"), job.read("items.json"), seen


class Storyline(unittest.TestCase):
    def test_each_shot_is_written_from_its_entry_and_the_one_before_and_holds_only_who_is_in_frame(self):
        dr, it, seen = run(); shots = [u for s, u in seen if "ONE shot" in s]
        self.assertEqual(dr["storyline"]["shots"][1]["characters"], ["harry"]); self.assertEqual(it["items"][1]["characters"], ["harry"])
        self.assertIn("THIS SHOT: Harry dashes ahead.", shots[0]); self.assertIn("The next shot will show: Harry sleeps", shots[0])
        self.assertIn("The shot before: Harry dashes ahead.", shots[1]); self.assertIn("THIS SHOT: Harry sleeps under the oak.", shots[1]); self.assertIn("oak halfway on the far side", shots[1])

    def test_every_picture_is_checked_against_its_storyline_state(self):
        dr, it, seen = run()
        self.assertTrue(all(x.get("expect", {}).get("all") for x in it["items"])); self.assertTrue(it["items"][1]["expect"]["pose"].startswith("Harry asleep under the oak, alone in frame."))

    def test_without_a_storyline_or_with_the_old_director_the_shots_are_written_as_before(self):
        dr, it, seen = run(story=None); self.assertNotIn("storyline", dr); self.assertFalse(any("STORYLINE." in u for s, u in seen if "ONE shot" in s))
        old = copy.deepcopy(CFG); old["director"]["take_quality"] = False
        dr, it, seen = run(cfg=old); self.assertNotIn("storyline", dr); self.assertFalse(any("storyline and continuity" in s for s, u in seen))


class EmptyShot(unittest.TestCase):
    def test_a_shot_the_storyline_leaves_empty_keeps_the_lead(self):
        st = copy.deepcopy(STORY); st["shots"][0]["characters"] = []
        dr, it, seen = run(story=st); self.assertTrue(it["items"][0]["characters"])                                 # never a picture without the people


class Resilience(unittest.TestCase):
    def test_a_two_step_jump_in_shot_size_is_sent_back_once(self):
        st = copy.deepcopy(STORY); st["shots"][1]["size"] = "close"; asked = []
        def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
            if "storyline and continuity" in system: err = check(st); asked.append(err); err = check(st) if err else err; assert err is None; return copy.deepcopy(st)
            raise llm.LLMError("only the storyline is under test")
        an = {"kind": "story", "pace": "action", "goal": "", "intent": "i", "rules": [], "shot_list": [{"topic": "a", "purpose": "p"}, {"topic": "b", "purpose": "p"}]}
        dec = {"decisions": [], "style": {"look": "2D"}, "recurring": [], "cast": [{"id": "harry", "name": "Harry", "appearance": "x"}]}
        with mock.patch.object(llm, "ask_json", fake): out = director.storyline(CFG, {"query": "q"}, {}, an, dec, 2)
        self.assertIn("jump two shot sizes", asked[0]); self.assertEqual(out["shots"][1]["size"], "close")              # asked once, then the answer stands

    def test_each_place_used_twice_gets_one_empty_picture_and_its_shots_carry_it_and_are_checked_against_the_storyline(self):
        off = copy.deepcopy(CFG); off["director"]["picture_chain"] = False
        dr, it, seen = run(cfg=off)
        self.assertEqual([x["refs"][-1] for x in it["items"]], [x["number"] for x in it["portraits"] if x["id"] == "place_track"] * 2)
        place = [x for x in it["portraits"] if x["id"] == "place_track"][0]; self.assertIn("No people and no animals", place["prompt"]); self.assertIn("oak halfway", place["prompt"])
        e = it["items"][1]["expect"]; self.assertEqual(e["place"], "race track"); self.assertIn("Behind them: the oak trunk", e["pose"]); self.assertIn("Shot size: medium", e["pose"])
        self.assertIn("Reference image", it["items"][0]["image_prompt"])


class PictureChain(unittest.TestCase):
    def test_a_shot_in_the_same_place_is_drawn_from_the_previous_picture_without_portraits_or_place_picture(self):
        on = copy.deepcopy(CFG); on["director"]["picture_chain"] = True; st = copy.deepcopy(STORY); st["shots"][1]["size"] = "wide"
        dr, it, seen = run(story=st, cfg=on); a, b = it["items"]
        self.assertNotIn("prev", a); self.assertTrue(a.get("refs"))                                    # the first shot of a place: its portraits / place picture as before
        self.assertTrue(b.get("prev")); self.assertNotIn("refs", b)                                    # drawn portraits and the place picture left out: only the previous picture
        self.assertIn("Reference image 1 is the previous moment of this same scene", b["image_prompt"]); self.assertIn("The change: the action.", b["image_prompt"]); self.assertTrue(b["expect"]["all"])
        place = [x for x in it["portraits"] if x["id"] == "place_track"][0]; self.assertIn("never a plain or white background", place["prompt"]); self.assertEqual(place["check"], "race track"); self.assertTrue(place["empty"])

    def test_a_new_shot_size_is_drawn_on_its_own_so_the_framing_can_change(self):
        on = copy.deepcopy(CFG); on["director"]["picture_chain"] = True
        dr, it, seen = run(cfg=on); self.assertFalse(any(x.get("prev") for x in it["items"]))      # wide -> medium

    def test_a_new_place_is_not_chained(self):
        on = copy.deepcopy(CFG); on["director"]["picture_chain"] = True; st = copy.deepcopy(STORY)
        st["places"].append({"id": "lane", "name": "lane", "layout": "a lane"}); st["shots"][1]["place"] = "lane"
        dr, it, seen = run(story=st, cfg=on); self.assertFalse(any(x.get("prev") for x in it["items"]))


class World(unittest.TestCase):
    IDS = {"rabbit", "turtle"}
    def shot(self, place, chars, world, moves=()): return {"place": place, "characters": chars, "world": {c: {"at": v, "condition": ""} for c, v in world.items()}, "moves": list(moves)}

    def test_a_character_acts_only_where_it_is_and_stays_until_moved(self):
        good = [self.shot("start", ["rabbit", "turtle"], {"rabbit": "start", "turtle": "start"}), self.shot("oak", ["rabbit"], {"rabbit": "oak", "turtle": "start"}, ["rabbit"]),
                self.shot("finish", ["turtle"], {"rabbit": "oak", "turtle": "finish"}, ["turtle"])]
        self.assertEqual(director.world_errors(good, self.IDS), [])
        wakes = good + [self.shot("finish", ["rabbit"], {"rabbit": "finish", "turtle": "finish"})]          # the sleeping rabbit wakes at the finish: it never went there
        errs = director.world_errors(wakes, self.IDS); self.assertEqual(len(errs), 1); self.assertIn("shot 4: rabbit is at finish but was at oak", errs[0])
        self.assertIn("in frame but is at oak", director.world_errors([self.shot("finish", ["rabbit"], {"rabbit": "oak"})], self.IDS)[0])

    def test_a_storyline_without_a_world_is_not_judged(self):
        self.assertEqual(director.world_errors(STORY["shots"], {"harry", "ginny"}), [])

    def test_the_world_is_shown_to_the_shot_writer(self):
        st = copy.deepcopy(STORY); st["shots"][1]["world"] = {"harry": {"at": "track", "condition": "asleep"}}
        dr, it, seen = run(story=st); u = [u for s2, u in seen if "ONE shot" in s2][1]; self.assertIn("The world now: harry at race track, asleep.", u)


class Continuity(unittest.TestCase):
    def test_same_place_size_and_characters_continue_as_one_take(self):
        st = [{"place": "a", "size": "wide", "characters": ["x", "y"]}, {"place": "a", "size": "wide", "characters": ["y", "x"]}, {"place": "a", "size": "medium", "characters": ["x", "y"]},
              {"place": "b", "size": "medium", "characters": ["x", "y"]}, {"place": "b", "size": "medium", "characters": ["x"]}]
        sl = [{"characters": x["characters"]} for x in st]; director.continuity(sl, st)
        self.assertEqual([bool(x.get("continues")) for x in sl], [False, True, False, False, False])      # a new size, a new place, a new cast: a cut


class OneCamera(unittest.TestCase):
    def test_every_shot_uses_the_pieces_one_camera_angle_unless_it_names_another(self):
        st = copy.deepcopy(STORY); st["camera"] = "eye level from the side"; st["shots"][0]["camera"] = "same"; st["shots"][1]["camera"] = ""
        dr, it, seen = run(story=st); self.assertEqual([x["camera"] for x in dr["storyline"]["shots"]], ["eye level from the side"] * 2)
        self.assertTrue(all("camera: eye level from the side" in u for s, u in seen if "ONE shot" in s))
