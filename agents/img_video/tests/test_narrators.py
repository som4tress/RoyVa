"""Several narrators (for example a male and a female anchor trading lines): the director, the storyboard and the voice step. Everything here is OPTIONAL: with fewer than two narrators the old single-voice path must stay exactly as it was (see test_baseline_single_voice)."""
import copy
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import config, director, llm, video, voices
from img_video.jobs import Job
from test_baseline_single_voice import H
from test_director_cast import CAPS, CFG, ONE, SCENE, make_fake

TWO_NARRATORS = [{"id": "ana", "label": "Ana, the female anchor", "gender": "female"}, {"id": "ben", "label": "Ben, the male anchor", "gender": "male"}]
OLD_NARRATED_ANALYZE_HASH = "658eaacc196f7b7a"          # the analyze prompt of a narrated video before this feature (test_baseline pins the others)


def fake_with_narrators(narrators, seen=None, speakers=("ana", "ben"), emotion="dry"):
    base = make_fake(ONE, [["harry"], ["harry"]], seen)
    n = [0]
    def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        if "before anything is drawn. First" in system:
            seen is not None and seen.append((system, user))
            o = {"kind": "story", "intent": "i", "audience": "a", "characters": ONE, "rules": ["r"], "open_details": ["d"], "title": "T", "narration_voice": "a neutral narrator", "narrators": narrators,
                 "shot_list": [{"topic": f"t{i}", "purpose": "p", "characters": ["harry"]} for i in (1, 2)]}
            assert check is None or check(o) is None; return o
        if "ONE shot" in system:
            seen is not None and seen.append((system, user))
            o = {"rules_applied": "r", "scene": dict(SCENE), "caption": "cap", "motion": "slow pan", "narration": "short line", "speaker": speakers[n[0] % len(speakers)], "emotion": emotion}; n[0] += 1
            err = check(o) if check else None; err = check(o) if err and ("repeats line" in err or "too short" in err) else err; err = check(o) if err and ("repeats line" in err or "too short" in err) else err; assert err is None, err; return o
        return base(c, system, user, temperature, max_tokens, check, attempts)
    return fake


def cfg_with_refs(tmp):
    cfg = copy.deepcopy(CFG); d = Path(tmp) / "refs"; d.mkdir()
    for g in ("male", "female"): (d / f"{g}.wav").write_bytes(b"RIFF")
    (d / "manifest.json").write_text('{"male": {"file": "male.wav"}, "female": {"file": "female.wav"}}')
    cfg["voice"] = dict(cfg["voice"], refs_dir=str(d)); return cfg


def direct(narrators, cfg, seen=None, **kw):
    with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake_with_narrators(narrators, seen, **kw)):
        job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True})
        job.write("plan.json", {"count": 2, "needs_web": False, "research_questions": [], "tone": "satirical", "narrated": True}); job.write("research.json", [])
        director.direct(job, cfg, CAPS); return job.read("direction.json")


class Normalizing(unittest.TestCase):
    def test_two_narrators_are_kept(self):
        got = voices.norm_narrators([{"id": "Ana!", "label": "Ana", "gender": "Female"}, {"label": "Ben the anchor", "gender": "MALE"}])
        self.assertEqual([(x["id"], x["gender"]) for x in got], [("ana", "female"), ("ben_the_anchor", "male")])

    def test_no_valid_narrator_means_the_old_single_voice(self):
        for raw in (None, [], "x", [{"label": "A", "gender": "robot"}], [{"label": "Ana"}]):
            self.assertEqual(voices.norm_narrators(raw), [], raw)

    def test_one_valid_narrator_is_kept_so_that_a_voice_can_be_asked_for_by_gender(self):
        self.assertEqual([(x["id"], x["gender"]) for x in voices.norm_narrators([{"label": "Ana, news reader", "gender": "female"}])], [("ana_news_reader", "female")])
        self.assertEqual(len(voices.norm_narrators([{"label": "A", "gender": "robot"}, {"label": "B", "gender": "female"}])), 1)                  # the invalid one is dropped
        self.assertEqual(len(voices.norm_narrators([{"id": "a", "gender": "male"}, {"id": "a", "gender": "male"}])), 1)                            # duplicates collapse

    def test_at_most_three_narrators(self):
        raw = [{"id": f"n{i}", "label": f"N{i}", "gender": "male" if i % 2 else "female"} for i in range(6)]
        self.assertEqual(len(voices.norm_narrators(raw)), 3)

    def test_emotions_fall_back_to_the_default_voice_settings(self):
        emo = {"dry": [0.35, 0.6]}
        self.assertEqual(voices.emotion_params(emo, "dry", 0.4, 0.5), (0.35, 0.6))
        self.assertEqual(voices.emotion_params(emo, "nonsense", 0.4, 0.5), (0.4, 0.5)); self.assertEqual(voices.emotion_params(emo, None, 0.4, 0.5), (0.4, 0.5))

    def test_the_voice_worker_arguments_for_a_shot(self):
        self.assertEqual(voices.shot_args({"i": 1, "narration": "x"}, 0.4, 0.5), (0.4, 0.5, {}))           # the old path: the global settings, no reference
        self.assertEqual(voices.shot_args({"voice_ref": "/r/f.wav", "exaggeration": 0.6, "cfg_weight": 0.45}, 0.4, 0.5), (0.6, 0.45, {"audio_prompt_path": "/r/f.wav"}))

    def test_refs_are_found_by_gender_and_a_missing_pool_fails_clearly(self):
        with tempfile.TemporaryDirectory() as t:
            cfg = cfg_with_refs(t); refs = voices.load_refs(cfg)
            self.assertTrue(refs["male"].endswith("male.wav") and refs["female"].endswith("female.wav"))
            voices.require_refs(cfg, voices.norm_narrators(TWO_NARRATORS))
            (Path(cfg["voice"]["refs_dir"]) / "female.wav").unlink()
            with self.assertRaises(RuntimeError) as c: voices.require_refs(cfg, voices.norm_narrators(TWO_NARRATORS))
            self.assertIn("make_voice_refs", str(c.exception))


class ShotFormatAndCheck(unittest.TestCase):
    def test_default_format_is_untouched(self):
        self.assertEqual(director.shot_format(True, True), director.SHOT_FORMAT); self.assertEqual(director.shot_format(True, True, None, None), director.SHOT_FORMAT)

    def test_two_narrators_add_speaker_and_emotion(self):
        f = director.shot_format(True, True, ["ana", "ben"], ["dry", "amused"])
        self.assertTrue(f.startswith(director.SHOT_FORMAT[:-1])); self.assertIn('"speaker"', f); self.assertIn("ana, ben", f); self.assertIn('"emotion"', f); self.assertIn("dry, amused", f)

    def test_the_speaker_instruction_does_not_depend_on_the_emotion_table(self):
        f = director.shot_format(True, True, ["ana", "ben"], []); self.assertIn('"speaker"', f); self.assertNotIn('"emotion"', f)

    def test_check_requires_a_listed_speaker_only_with_narrators(self):
        ok = {"scene": dict(SCENE), "caption": "c", "motion": "m", "narration": "x"}
        self.assertIsNone(director._shot_check(50)(ok))                                                    # the old check
        chk = director._shot_check(50, None, True, True, ["ana", "ben"])
        self.assertIn("speaker", chk(ok)); self.assertIn("speaker", chk({**ok, "speaker": "zed"})); self.assertIsNone(chk({**ok, "speaker": "ben"}))


class DirectorWithNarrators(unittest.TestCase):
    def test_two_narrators_flow_into_the_direction(self):
        with tempfile.TemporaryDirectory() as t:
            seen = []; dr = direct(TWO_NARRATORS, cfg_with_refs(t), seen)
        self.assertEqual([n["id"] for n in dr["narrators"]], ["ana", "ben"])
        self.assertEqual([s["speaker"] for s in dr["shots"]], ["ana", "ben"]); self.assertEqual([s["emotion"] for s in dr["shots"]], ["dry", "dry"])
        an = [u for s, u in seen if "before anything is drawn. First" in s][0]; self.assertIn('"narrators"', an)
        shot = [u for s, u in seen if "ONE shot" in s][0]; self.assertIn('"speaker"', shot)

    def test_the_narrated_analyze_prompt_only_gained_the_narrators_clause(self):
        seen = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", make_fake(ONE, [["harry"]], seen)):
            job = Job.create(d, {"query": "q", "count": 1, "aspect": "16:9", "video": True})
            job.write("plan.json", {"count": 1, "needs_web": False, "research_questions": [], "tone": "mysterious", "narrated": True}); job.write("research.json", [])
            director.direct(job, CFG, CAPS)
        an = [u for s, u in seen if "before anything is drawn. First" in s][0]
        self.assertIn(director.NARRATORS_CLAUSE, an); self.assertEqual(H(an.replace(director.NARRATORS_CLAUSE, "").replace(director.MUSIC_CLAUSE_TQ, "").replace(director.MUSIC_CLAUSE, "").replace(director.PACE_FIELD, "").replace(director.GOAL_FIELD, "").replace(director.KEEP_IN_VIEW, "").replace(director.VOICE_IN_CHARACTER, "")), OLD_NARRATED_ANALYZE_HASH)

    def test_no_narrators_keeps_the_old_shape(self):
        for raw in ([], None):
            dr = direct(raw, CFG, speakers=("ana",)); self.assertNotIn("narrators", dr)
            self.assertTrue(all("speaker" not in s and "emotion" not in s for s in dr["shots"]), raw)

    def test_one_narrator_sets_the_voice_by_gender_without_speakers_or_turns(self):
        with tempfile.TemporaryDirectory() as t:
            seen = []; dr = direct([TWO_NARRATORS[0]], cfg_with_refs(t), seen)
        self.assertEqual([(n["id"], n["gender"]) for n in dr["narrators"]], [("ana", "female")]); self.assertTrue(all("speaker" not in s and "emotion" not in s for s in dr["shots"]))
        shot = [u for s, u in seen if "ONE shot" in s][0]; self.assertNotIn('"speaker"', shot); self.assertNotIn("taking turns", shot); self.assertIn("Ana, the female anchor", shot)

    def test_a_missing_voice_pool_stops_the_job_before_anything_is_drawn(self):
        cfg = copy.deepcopy(CFG); cfg["voice"] = dict(cfg["voice"], refs_dir="/nonexistent/refs")
        with self.assertRaises(RuntimeError) as c: direct(TWO_NARRATORS, cfg)
        self.assertIn("make_voice_refs", str(c.exception))


class StoryboardWithNarrators(unittest.TestCase):
    def build(self, cfg, narrators, shots):
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True})
            job.write("plan.json", {"narrated": True}); job.write("result.json", {"title": "T", "images": [{"path": "a.png", "topic": "t1"}, {"path": "b.png", "topic": "t2"}]})
            job.write("direction.json", {"shots": shots, **({"narrators": narrators} if narrators else {})}); video.storyboard(job, cfg, CAPS); return job.read("video/storyboard.json")

    def test_each_shot_gets_its_voice_reference_and_emotion_settings(self):
        with tempfile.TemporaryDirectory() as t:
            cfg = cfg_with_refs(t); cfg["emotions"] = {"dry": [0.35, 0.6], "amused": [0.6, 0.45]}
            sb = self.build(cfg, TWO_NARRATORS, [{"motion": "m", "narration": "n1", "speaker": "ana", "emotion": "dry"}, {"motion": "m", "narration": "n2", "speaker": "ben", "emotion": "who knows"}])
            s1, s2 = sb["shots"]
            self.assertTrue(s1["voice_ref"].endswith("female.wav") and s2["voice_ref"].endswith("male.wav"))
            self.assertEqual((s1["exaggeration"], s1["cfg_weight"]), (0.35, 0.6)); self.assertEqual((s2["exaggeration"], s2["cfg_weight"]), (CFG["voice"]["exaggeration"], CFG["voice"]["cfg_weight"]))
            self.assertEqual([x["id"] for x in sb["narrators"]], ["ana", "ben"])

    def test_one_narrator_gives_every_shot_that_gender_s_reference(self):
        with tempfile.TemporaryDirectory() as t:
            cfg = cfg_with_refs(t); sb = self.build(cfg, [TWO_NARRATORS[0]], [{"motion": "m", "narration": "n1"}, {"motion": "m", "narration": "n2"}])
            self.assertTrue(all(s["voice_ref"].endswith("female.wav") for s in sb["shots"])); self.assertEqual([n["id"] for n in sb["narrators"]], ["ana"])

    def test_without_narrators_the_storyboard_is_the_old_one(self):
        sb = self.build(CFG, None, [{"motion": "m1", "narration": "n1"}, {"motion": "m2", "narration": "n2"}])
        self.assertEqual(sb["shots"][0], {"i": 1, "image": "a.png", "topic": "t1", "motion": "m1", "narration": "n1"}); self.assertNotIn("narrators", sb)


if __name__ == "__main__":
    unittest.main()
