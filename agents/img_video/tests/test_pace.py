"""[director] take_quality: the detected pace drives each shot's motion, a photo gives looks and never a pose, and a song gets a tempo."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import director, llm, music, songgen, video
from img_video.jobs import Job

from test_director_cast import CAPS, CFG, ONE, make_fake


class Pose(unittest.TestCase):
    def test_pose_items_leave_a_photo_look_unless_the_request_asks_for_that_pose(self):
        subs = [[{"at": "only", "kind": "animal", "what": "dog", "look": "chocolate labrador, sitting posture, floppy ears"}], [{"at": "left", "look": "white shirt, standing, khaki pants"}]]
        self.assertEqual([s[0]["look"] for s in director.strip_pose(subs, "Leo runs through Hogwarts")], ["chocolate labrador, floppy ears", "white shirt, khaki pants"])
        self.assertEqual(director.strip_pose(subs, "my dog sitting by the fire")[0][0]["look"], "chocolate labrador, sitting posture, floppy ears")


class Pace(unittest.TestCase):
    def run_direct(self, pace, cfg=CFG):
        seen = []; base = make_fake(ONE, [["harry"]] * 2, seen)
        def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
            o = base(c, system, user, temperature, max_tokens, check, attempts)
            return dict(o, pace=pace) if "before anything is drawn. First" in system else o
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 2, "needs_web": False, "research_questions": [], "tone": "t", "narrated": False}); job.write("research.json", [])
            director.direct(job, cfg, CAPS); return job.read("direction.json"), [u for s, u in seen if "ONE shot" in s]

    def test_each_shot_gets_the_motion_rule_of_the_detected_pace(self):
        for pace in director.PACES:
            dr, shots = self.run_direct(pace); self.assertEqual(dr["pace"], pace); self.assertTrue(all(director.PACE_RULES[pace] in u for u in shots), pace)

    def test_an_unknown_pace_or_the_old_director_adds_no_rule(self):
        dr, shots = self.run_direct("frantic"); self.assertNotIn("pace", dr); self.assertFalse(any(r in u for r in director.PACE_RULES.values() for u in shots))
        old = copy.deepcopy(CFG); old["director"]["take_quality"] = False
        dr, shots = self.run_direct("action", old); self.assertFalse(any(r in u for r in director.PACE_RULES.values() for u in shots))


class Tempo(unittest.TestCase):
    def test_the_directors_tempo_reaches_the_song_service(self):
        sent = []
        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b"RIFF" + bytes(2000)
        def urlopen(req, timeout=None): sent.append(json.loads(req.data)); return R()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(songgen.urllib.request, "urlopen", urlopen):
            c = copy.deepcopy(CFG); c["music"] = dict(c.get("music") or {}, generate=True, service_url="http://x")
            music.make(c, "upbeat pop", "[Chorus] Leo", 30, d, lambda m: None, bpm=120); music.make(c, "ballad", "", 30, d, lambda m: None)
        self.assertEqual(sent[0]["bpm"], 120); self.assertNotIn("bpm", sent[1])

    def test_a_tempo_is_kept_only_when_it_is_a_sane_number(self):
        for bpm, want in ((120, 120), (300, None), ("fast", None), (True, None)):
            an = {"characters": [], "shot_list": [{"topic": "t", "purpose": "p"}], "music": {"mood": "pop", "bpm": bpm}}; director._norm_cast(an, 1)
            self.assertEqual(an["music"].get("bpm"), want, bpm)


if __name__ == "__main__":
    unittest.main()


class LineFill(unittest.TestCase):
    def test_a_too_short_line_is_asked_once_to_fill_its_shot_then_accepted(self):
        sc = {"subject": "s", "setting": "t", "colors": "c"}; o = {"scene": sc, "caption": "c", "motion": "m", "narration": "Too short."}
        chk = director._shot_check(80, None, True, True, tq=True, min_chars=60)
        self.assertIn("too short", chk(o)); self.assertIsNone(chk(o))
        self.assertIsNone(director._shot_check(80, None, True, True, tq=True, min_chars=0)(dict(o)))          # without a minimum nothing is asked

    def test_the_minimum_fills_the_clip_at_the_voice_speeds_we_allow(self):
        rate = 18.2; budget = video.narration_budget(CAPS, stitched=True); low = int(budget * director.FILL) / rate
        self.assertGreaterEqual(low / video.MIN_TEMPO + video.STITCH_GAP, video.clip_seconds(CAPS) - CAPS["padding"]["crossfade_seconds"] - 0.6)    # the shortest allowed line, slowed to 0.92x, nearly fills its clip


class Direction(unittest.TestCase):
    def run_direct(self, pace, goal=""):
        seen = []; base = make_fake(ONE, [["harry"]] * 2, seen)
        def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
            o = base(c, system, user, temperature, max_tokens, check, attempts)
            return dict(o, pace=pace, goal=goal) if "before anything is drawn. First" in system else o
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 2, "needs_web": False, "research_questions": [], "tone": "t", "narrated": False}); job.write("research.json", [])
            director.direct(job, CFG, CAPS); return [u for s, u in seen if "fixing every open detail" in s][0], [u for s, u in seen if "ONE shot" in s]

    def test_a_goal_is_fixed_only_when_the_request_travels_toward_one(self):
        dec, shots = self.run_direct("action", "the finish line"); self.assertIn("toward a goal (the finish line)", dec); self.assertTrue(all("The goal (the finish line)" in u for u in shots))
        dec, shots = self.run_direct("action", ""); self.assertIn(director.DIRECTION_DECISION, dec); self.assertNotIn("toward a goal", dec); self.assertFalse(any("The goal (" in u for u in shots))       # a stroll: one direction, no goal
        dec, shots = self.run_direct("presenting", "the finish line"); self.assertNotIn("toward a goal", dec)          # a goal only means something when the pace is action

    def test_only_a_travelling_piece_decides_a_direction_and_its_shots_keep_it(self):
        dec, shots = self.run_direct("action"); self.assertIn(director.DIRECTION_DECISION, dec); self.assertTrue(all("direction of travel fixed in the decisions" in u for u in shots))
        for pace in ("presenting", "scenic", "calm"):
            dec, shots = self.run_direct(pace); self.assertNotIn(director.DIRECTION_DECISION, dec); self.assertFalse(any("direction of travel" in u for u in shots), pace)


class FixedObjects(unittest.TestCase):
    def test_a_recurring_object_the_scene_names_gets_its_fixed_words_and_others_do_not(self):
        rec = [{"object": "finish line", "appearance": "red and white ribbon between two wooden posts", "placement": "strung across the path at its right end"}, {"object": "oak tree", "appearance": "large old oak", "placement": "left of the path"}]
        got = director.fixed_objects(rec, {"subject": "Turtle crosses the finish line near the oak tree", "setting": "forest path"}, goal="the finish line")
        self.assertEqual([(g["label"], g["prop"], g["goal"]) for g in got], [("finish line", True, True), ("oak tree", True, False)])          # the goal first; objects are droppable, never musts
        self.assertTrue(all(len(g["outfit"]) <= director.OBJECT_CHARS for g in got)); self.assertTrue(got[0]["outfit"].startswith("red and white ribbon"))
        self.assertEqual(director.fixed_objects(rec, {"subject": "Rabbit runs", "setting": "dirt path"}), []); self.assertEqual(director.fixed_objects("junk", {"subject": "x"}), [])


class PromptIntegrity(unittest.TestCase):
    def test_objects_go_first_the_look_stays_and_a_character_line_is_never_squeezed_to_its_name(self):
        from img_video import compose
        people = [{"label": "Turtle", "outfit": "small green turtle, dark green shell, orange skin", "fixed": True}, {"label": "Finish line", "outfit": "red and white ribbon between two posts", "prop": True}]
        r = compose.compose(people, "Turtle crosses the line " + "x " * 120, ["Race track", "top-down view"], "bright greens", [("look", "2D vector animation, clean lines"), ("palette", "bright")], 320, 18, keep_look=True, min_words=3)
        self.assertIn("2D vector animation", r["style"]); self.assertIn("red and white ribbon between two posts", r["dropped"][0] + " " + " ".join(r["dropped"]))
        squeezed = compose.compose(people, "t", ["Race track"], "", [("look", "2D")], 60, 0, fix=lambda t, room: "Turtle: Turtle. Finish line: Ribbon.", min_words=3)
        self.assertNotIn("Turtle: Turtle.", squeezed["prompt"])                                                            # the squeezed rewrite is refused (the word cut is the fallback)

    def test_a_damaged_prompt_is_repaired_and_reported(self):
        scene = {"subject": "Turtle walks", "setting": "path near the right edge", "colors": "greens"}; people = [{"label": "Turtle", "outfit": "small green turtle, dark shell"}]
        p, st, fixes = director.check_prompt("Turtle: small green turtle, dark shell. Turtle walks. Setting: path, near the far right edg", "", "2D vector animation", people, scene)
        self.assertTrue(p.endswith(".") and "edg" not in p); self.assertEqual(st, "2D vector animation"); self.assertEqual(len(fixes), 2)
        p2, st2, fixes2 = director.check_prompt("Turtle: small green turtle, dark shell. Turtle walks.", "2D vector animation", "2D vector animation", people, scene); self.assertEqual(fixes2, [])
