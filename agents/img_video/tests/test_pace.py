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


class Progression(unittest.TestCase):
    def test_each_shot_is_written_from_the_state_before_with_its_change_and_without_showing_the_next(self):
        sl = [{"topic": "start", "state": "Rabbit and Turtle at the start line, morning sun"}, {"topic": "sprint", "state": "Rabbit far ahead, Turtle walking behind", "change": "the action: the race starts"},
              {"topic": "nap", "state": "Rabbit asleep under the oak tree, alone"}]
        n = director.progression_note(sl, 2)
        self.assertIn("In the shot before: Rabbit and Turtle at the start line", n); self.assertIn("Now: Rabbit far ahead", n); self.assertIn("What changes: the action", n); self.assertIn('"nap": do not show or say that yet', n)
        self.assertNotIn("In the shot before", director.progression_note(sl, 1)); self.assertNotIn("do not show", director.progression_note(sl, 3))

    def test_the_plan_asks_for_state_and_change_and_the_writer_and_the_check_get_them(self):
        seen = []; base = make_fake(ONE, [["harry"]] * 2, seen)
        def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
            o = base(c, system, user, temperature, max_tokens, check, attempts)
            if "before anything is drawn. First" in system: o = dict(o, shot_list=[dict(x, state=f"state {k}", change=f"change {k}") for k, x in enumerate(o["shot_list"], 1)])
            return o
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 2, "needs_web": False, "research_questions": [], "tone": "t", "narrated": False}); job.write("research.json", [])
            director.direct(job, CFG, CAPS)
        an = [u for s, u in seen if "before anything is drawn. First" in s][0]; shots = [u for s, u in seen if "ONE shot" in s]
        self.assertIn(director.PROGRESSION_FIELD, an); self.assertIn(director.PROGRESSION_RULE, an)
        self.assertIn("Now: state 1", shots[0]); self.assertIn("In the shot before: state 1", shots[1]); self.assertIn("What changes: change 2", shots[1])
