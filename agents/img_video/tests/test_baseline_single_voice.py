"""Pins what the director, the storyboard and the voice step do TODAY for pictures, silent videos and single-narrator videos, so that adding several narrators cannot change them.
The hashes are of the exact prompt texts the local model receives (captured before the multi-narrator work started)."""
import hashlib
import tempfile
import unittest
from unittest import mock

from img_video import config, director, llm, video
from img_video.jobs import Job
from test_director_cast import CAPS, CFG, ONE, make_fake
import copy as _copy
OLD = _copy.deepcopy(CFG); OLD.setdefault("director", {})["take_quality"] = False      # these tests pin the old director ([director] take_quality off)


H = lambda s: hashlib.sha256(s.encode()).hexdigest()[:16]
SHOT_KEYS = ["caption", "cast_line", "characters", "dropped", "fit", "motion", "narration", "prompt", "purpose", "rules_applied", "scene", "secs", "style", "topic"]
DIRECTION_KEYS = ["audience", "cast", "decisions", "intent", "kind", "narration_voice", "open_details", "recurring", "rules", "shots", "style", "style_line", "title"]


def run(video_on, narrated):
    seen = []
    with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", make_fake(ONE, [["harry"]], seen)):
        job = Job.create(d, {"query": "q", "count": 1, "aspect": "16:9", "video": video_on})
        job.write("plan.json", {"count": 1, "needs_web": False, "research_questions": [], "tone": "mysterious", "narrated": narrated}); job.write("research.json", [])
        director.direct(job, OLD, CAPS)
        dr = job.read("direction.json")
    an = [u for s, u in seen if "before anything is drawn. First" in s][0]; shot = [u for s, u in seen if "ONE shot" in s][0]
    return an, shot, dr


class Baseline(unittest.TestCase):
    def test_picture_set_prompts_are_unchanged(self):
        an, shot, dr = run(False, False)
        self.assertEqual((H(an.replace(director.KEEP_IN_VIEW, "")), H(shot)), ("a6d15fac709ea913", "72066c33ad8f805f"))
        self.assertEqual(sorted(dr["shots"][0]), SHOT_KEYS); self.assertEqual(sorted(dr), DIRECTION_KEYS)

    def test_silent_video_prompts_are_unchanged(self):
        an, shot, dr = run(True, False)
        self.assertEqual((H(an.replace(director.MUSIC_CLAUSE, "").replace(director.KEEP_IN_VIEW, "")), H(shot)), ("a6d15fac709ea913", "2b2c23998bf83ab8"))          # the analyze prompt of a video gained only the optional music clause (test_music)
        self.assertEqual(sorted(dr["shots"][0]), SHOT_KEYS); self.assertEqual(sorted(dr), DIRECTION_KEYS)

    def test_narrated_video_shot_prompt_and_output_shape(self):
        an, shot, dr = run(True, True)
        self.assertEqual(H(shot), "a6feecb228c129f3")   # 2026-11-30: the narrated writer prompt now asks for one continuous script of fuller lines ([director] min_narration_share)
        self.assertEqual(sorted(dr["shots"][0]), SHOT_KEYS); self.assertEqual(sorted(dr), DIRECTION_KEYS)
        self.assertNotIn("speaker", shot); self.assertNotIn("emotion", shot)

    def test_shot_format_text_is_unchanged(self):
        self.assertEqual(H(director.SHOT_FORMAT), "938a20840cb907ef")


class StoryboardAndVoice(unittest.TestCase):
    def test_storyboard_shape_for_a_single_voice_video(self):
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True})
            job.write("plan.json", {"narrated": True}); job.write("result.json", {"title": "T", "images": [{"path": "a.png", "topic": "t1"}, {"path": "b.png", "topic": "t2"}]})
            job.write("direction.json", {"shots": [{"motion": "m1", "narration": "n1"}, {"motion": "m2", "narration": "n2"}]})
            video.storyboard(job, OLD, CAPS); sb = job.read("video/storyboard.json")
        self.assertEqual(sorted(sb), ["clip_seconds", "narrated", "narration_char_budget", "out", "shots", "title", "wan"])
        self.assertEqual(sb["shots"][0], {"i": 1, "image": "a.png", "topic": "t1", "motion": "m1", "narration": "n1"})

    def test_voice_worker_is_called_with_the_same_arguments(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(video.subprocess, "run") as run_:
            run_.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            job = Job.create(d, {"query": "q", "count": 1, "aspect": "16:9", "video": True}); (video.vdir(job) / "storyboard.json").write_text("{}")
            video.voice(job, CFG, CAPS); sb = str(video.vdir(job) / "storyboard.json")
        argv = run_.call_args[0][0]
        self.assertEqual(argv[2:], [sb, str(CFG["voice"]["exaggeration"]), str(CFG["voice"]["cfg_weight"])])


if __name__ == "__main__":
    unittest.main()
