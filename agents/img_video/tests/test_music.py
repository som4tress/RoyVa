"""The music step: an optional track, matched by mood from a local library (made once by ACE-Step), mixed under the voices with ducking. Nothing changes for a request that does not ask for music."""
import copy
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import config, director, llm, music, video
from img_video.jobs import Job
from test_baseline_single_voice import H
from test_director_cast import CAPS, CFG, ONE, make_fake

LIB = [{"id": "upbeat_news", "file": "upbeat_news.wav", "mood": "upbeat punchy news-bumper feel, playful, good for satire or a news roundup", "seconds": 120, "source": "ACE-Step 1.5 (MIT)"},
       {"id": "romantic", "file": "romantic.wav", "mood": "romantic and tender, soft piano and strings, slow waltz feel", "seconds": 120, "source": "ACE-Step 1.5 (MIT)"},
       {"id": "rock_energetic", "file": "rock_energetic.wav", "mood": "energetic rock, driving guitars and drums, fast and loud", "seconds": 120, "source": "ACE-Step 1.5 (MIT)"}]


def make_lib(d, entries=LIB, missing=()):
    root = Path(d) / "music"; root.mkdir()
    for e in entries:
        if e["id"] not in missing: (root / e["file"]).write_bytes(b"RIFF")
    (root / "manifest.json").write_text(json.dumps(entries)); return root


def cfg_with_lib(root):
    c = copy.deepcopy(CFG); c["music"] = {"dir": str(root), "level_lufs": -26.0, "solo_lufs": -16.0, "duck": True, "generate": False}; return c


class Library(unittest.TestCase):
    def test_entries_with_a_file_are_loaded_and_the_others_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            lib = music.load_library(cfg_with_lib(make_lib(d, missing=("rock_energetic",))))
            self.assertEqual([e["id"] for e in lib], ["upbeat_news", "romantic"]); self.assertTrue(all(Path(e["path"]).is_file() for e in lib))

    def test_no_directory_no_manifest_or_a_broken_manifest_is_an_empty_library(self):
        with tempfile.TemporaryDirectory() as d:
            bare = copy.deepcopy(CFG); bare.pop("music", None)                                       # the shipped config points at the real library, which exists now
            self.assertEqual(music.load_library(bare), []); self.assertEqual(music.load_library(cfg_with_lib(Path(d) / "nothing")), [])
            root = Path(d) / "m"; root.mkdir(); (root / "manifest.json").write_text("{not json"); self.assertEqual(music.load_library(cfg_with_lib(root)), [])

    def test_a_missing_library_stops_the_job_with_a_message_that_says_what_to_run(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError) as c: music.require(cfg_with_lib(Path(d) / "nothing"))
            self.assertIn("library_moods.json", str(c.exception))
            music.require(cfg_with_lib(make_lib(d)))


class Choosing(unittest.TestCase):
    def pick(self, mood, answer=None, lib=None):
        with tempfile.TemporaryDirectory() as d:
            cfg = cfg_with_lib(make_lib(d)); fake = (lambda c, system, user, **k: {"id": answer}) if answer is not None else mock.Mock(side_effect=llm.LLMError("down"))
            with mock.patch.object(llm, "ask_json", fake):
                got = music.choose(cfg, {"mood": mood}); return got and got["id"]

    def test_the_writer_picks_one_track_by_id(self):
        self.assertEqual(self.pick("upbeat satirical news roundup", "upbeat_news"), "upbeat_news"); self.assertEqual(self.pick("a love song", "romantic"), "romantic")

    def test_an_id_that_is_not_in_the_library_is_ignored_and_the_words_decide(self):
        self.assertEqual(self.pick("energetic rock for a race", "no_such_track"), "rock_energetic")

    def test_when_the_writer_is_down_the_words_decide_and_no_overlap_means_no_music(self):
        self.assertEqual(self.pick("tender romantic piano"), "romantic"); self.assertIsNone(self.pick("zzz qqq"))

    def test_no_mood_means_no_track(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = cfg_with_lib(make_lib(d)); self.assertIsNone(music.choose(cfg, None)); self.assertIsNone(music.choose(cfg, {})); self.assertIsNone(music.choose(cfg, {"mood": "  "}))


ANALYZE_NO_MUSIC_HASH = "2eedc92ed0815a62"                # the analyze prompt of a silent video and of a picture set before this step (test_baseline pins the others)


class DirectorField(unittest.TestCase):
    def run_direct(self, video_on=True, narrated=False, music_answer=None, request_music=None):
        seen = []; base = make_fake(ONE, [["harry"]], seen)               # one shot, like the baseline pins
        def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
            o = base(c, system, user, temperature, max_tokens, check, attempts)
            if "before anything is drawn. First" in system and music_answer is not None: o = dict(o, music=music_answer)
            return o
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
            req = {"query": "q", "count": 1, "aspect": "16:9", "video": video_on, **({"music": request_music} if request_music else {})}
            job = Job.create(d, req); job.write("plan.json", {"count": 1, "needs_web": False, "research_questions": [], "tone": "mysterious", "narrated": narrated}); job.write("research.json", [])      # the tone of the baseline pins
            c = copy.deepcopy(CFG); c["music"] = {"dir": str(make_lib(d)), "level_lufs": -26.0, "solo_lufs": -16.0, "duck": True, "generate": False}
            director.direct(job, c, CAPS); return job.read("direction.json"), [u for s, u in seen if "before anything is drawn. First" in s][0]

    def test_the_analyze_prompt_only_gained_the_music_clause_and_only_for_videos(self):
        _, an = self.run_direct(video_on=True, narrated=False)
        self.assertIn(director.MUSIC_CLAUSE_TQ, an); self.assertIn(director.PACE_FIELD, an)                     # take quality (default): the music clause with genre, tempo and vocals, and the pace field
        self.assertEqual(H(an.replace(director.MUSIC_CLAUSE_TQ, "").replace(director.PACE_FIELD, "").replace(director.PROGRESSION_FIELD, "").replace(director.PROGRESSION_RULE, "").replace(director.KEEP_IN_VIEW, "")), ANALYZE_NO_MUSIC_HASH)
        _, pic = self.run_direct(video_on=False); self.assertNotIn(director.MUSIC_CLAUSE, pic); self.assertNotIn(director.MUSIC_CLAUSE_TQ, pic); self.assertNotIn(director.PACE_FIELD, pic); self.assertEqual(H(pic.replace(director.KEEP_IN_VIEW, "")), ANALYZE_NO_MUSIC_HASH)

    def test_a_music_answer_is_kept_in_the_direction_and_no_answer_leaves_the_old_shape(self):
        dr, _ = self.run_direct(music_answer={"mood": "  upbeat news  "}); self.assertEqual(dr["music"], {"mood": "upbeat news"})
        for none in (None, {}, {"mood": ""}, "a string", {"mood": 5}):
            dr, _ = self.run_direct(music_answer=none); self.assertNotIn("music", dr, none)

    def test_the_requests_own_music_wins_over_the_writers_and_pictures_ignore_music(self):
        dr, _ = self.run_direct(music_answer={"mood": "romantic"}, request_music={"mood": "rock"}); self.assertEqual(dr["music"], {"mood": "rock"})
        dr, _ = self.run_direct(video_on=False, music_answer={"mood": "x"}); self.assertNotIn("music", dr)

    def test_the_words_of_a_sung_song_are_kept_and_survive_the_requests_own_mood(self):
        dr, _ = self.run_direct(music_answer={"mood": "upbeat pop, piano, 120 bpm", "lyrics": "[Chorus]\nLeo   runs"}); self.assertEqual(dr["music"], {"mood": "upbeat pop, piano, 120 bpm", "lyrics": "[Chorus]\nLeo runs"})
        dr, _ = self.run_direct(music_answer={"mood": "pop", "lyrics": "la"}, request_music={"mood": "rock"}); self.assertEqual(dr["music"], {"mood": "rock", "lyrics": "la"})
        dr, _ = self.run_direct(music_answer={"mood": "pop", "lyrics": ""}); self.assertEqual(dr["music"], {"mood": "pop"})

    def test_a_missing_library_stops_the_job_before_anything_is_drawn(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", make_fake(ONE, [["harry"], ["harry"]])):
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True, "music": {"mood": "rock"}}); job.write("plan.json", {"count": 2, "needs_web": False, "research_questions": [], "tone": "t", "narrated": False}); job.write("research.json", [])
            with self.assertRaises(RuntimeError) as c: director.direct(job, cfg_with_lib(Path(d) / "none"), CAPS)
            self.assertIn("library_moods.json", str(c.exception))


class Storyboard(unittest.TestCase):
    def build(self, direction_extra, lib=True, narrated=False):
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True}); job.write("plan.json", {"narrated": narrated}); job.write("result.json", {"title": "T", "images": [{"path": "a.png", "topic": "t1"}, {"path": "b.png", "topic": "t2"}]})
            job.write("direction.json", {"shots": [{"motion": "m1"}, {"motion": "m2"}], **direction_extra})
            cfg = cfg_with_lib(make_lib(d)) if lib else CFG
            with mock.patch.object(llm, "ask_json", lambda c, s, u, **k: {"id": "upbeat_news"}): video.storyboard(job, cfg, CAPS)
            return job.read("video/storyboard.json")

    def test_a_song_is_generated_for_the_video_with_its_lyrics_and_a_failed_service_falls_back_to_the_library(self):
        from img_video import songgen
        asked = []
        def gen(cfg, caption, lyrics, seconds, dst, log=None, seed=None): asked.append((caption, lyrics, seconds)); Path(dst).write_bytes(b"RIFF"); return Path(dst)
        def build(fake):
            with tempfile.TemporaryDirectory() as d:
                job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True}); job.write("plan.json", {"narrated": False}); job.write("result.json", {"title": "T", "images": [{"path": "a.png", "topic": "t1"}, {"path": "b.png", "topic": "t2"}]})
                job.write("direction.json", {"shots": [{"motion": "m1"}, {"motion": "m2"}], "music": {"mood": "pop", "lyrics": "[Chorus] Leo"}})
                cfg = cfg_with_lib(make_lib(d)); cfg["music"]["generate"] = True
                with mock.patch.object(songgen, "generate", fake), mock.patch.object(llm, "ask_json", lambda c, s, u, **k: {"id": "upbeat_news"}): video.storyboard(job, cfg, CAPS)
                return job.read("video/storyboard.json")
        sb = build(gen); self.assertEqual((sb["music"]["id"], sb["music"]["source"]), ("generated", "generated")); self.assertEqual(asked[0][:2], ("pop, with vocals", "[Chorus] Leo"))
        self.assertGreaterEqual(asked[0][2], 2 * video.clip_seconds(CAPS))
        def down(*a, **k): raise songgen.SongError("not reachable")
        self.assertEqual(build(down)["music"]["id"], "upbeat_news")

    def test_with_take_quality_the_song_is_only_planned_in_the_storyboard_and_made_by_its_own_step(self):
        from img_video import songgen
        def gen(cfg, caption, lyrics, seconds, dst, log=None, seed=None): Path(dst).write_bytes(b"RIFF"); return Path(dst)
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True}); job.write("plan.json", {"narrated": False}); job.write("result.json", {"title": "T", "images": [{"path": "a.png", "topic": "t1"}, {"path": "b.png", "topic": "t2"}]})
            job.write("direction.json", {"shots": [{"motion": "m1"}, {"motion": "m2"}], "music": {"mood": "pop", "lyrics": "[Chorus] Leo"}})
            cfg = cfg_with_lib(make_lib(d)); cfg["music"]["generate"] = True
            video.storyboard(job, cfg, CAPS, defer_music=True); sb = job.read("video/storyboard.json")
            self.assertNotIn("music", sb); self.assertEqual((sb["music_plan"]["mood"], sb["music_plan"]["lyrics"]), ("pop", "[Chorus] Leo")); self.assertIsNone(video.sb_music(job, sb))
            with mock.patch.object(songgen, "generate", gen): video.music_track(job, cfg, CAPS)
            m = video.sb_music(job, sb); self.assertEqual((m["id"], m["level_lufs"]), ("generated", -16.0)); self.assertTrue(Path(m["path"]).is_file())

    def test_a_chosen_track_is_in_the_storyboard_and_without_music_the_storyboard_is_the_old_one(self):
        sb = self.build({"music": {"mood": "upbeat news"}}); self.assertEqual((sb["music"]["id"], sb["music"]["level_lufs"], sb["music"]["duck"]), ("upbeat_news", -16.0, True)); self.assertTrue(Path(sb["music"]["path"]).name == "upbeat_news.wav")      # no narration: the track is the only sound
        nar = self.build({"music": {"mood": "upbeat news"}}, narrated=True); self.assertEqual(nar["music"]["level_lufs"], -26.0)                                              # under narration: about 10 dB under the voice
        old = self.build({}); self.assertNotIn("music", old); self.assertEqual(sorted(old), ["clip_seconds", "narrated", "narration_char_budget", "out", "shots", "title", "wan"])


def tone(path, seconds, freq=440, vol=0.5):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}", "-af", f"volume={vol}", str(path)], check=True)


def level(path, start, length):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-ss", str(start), "-t", str(length), "-i", str(path), "-af", "volumedetect", "-vn", "-f", "null", "-"], capture_output=True, text=True)
    return float([l for l in r.stderr.splitlines() if "mean_volume" in l][0].split("mean_volume:")[1].split("dB")[0])


class Mixing(unittest.TestCase):
    def setUp(self): self.d = tempfile.mkdtemp(); self.dir = Path(self.d)

    def tearDown(self): shutil.rmtree(self.d, ignore_errors=True)

    def video_with_voice(self, seconds=12, voice=(4.5, 7.5)):
        """A black video whose audio is a 'voice' (a sine) only between voice[0] and voice[1] seconds."""
        v = self.dir / "v.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=black:s=160x90:d={seconds}", "-f", "lavfi", "-i", f"sine=frequency=200:duration={voice[1] - voice[0]}", "-filter_complex",
                        f"[1:a]volume=0.3,adelay={int(voice[0] * 1000)}|{int(voice[0] * 1000)},apad=whole_dur={seconds}[a]", "-map", "0:v", "-map", "[a]", "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(v)], check=True)
        return v

    def silent_video(self, seconds=8):
        v = self.dir / "s.mp4"; subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=black:s=160x90:d={seconds}", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(v)], check=True); return v

    def test_music_is_ducked_under_the_voice_and_the_same_outside_it(self):
        v = self.video_with_voice(); m = self.dir / "m.wav"; tone(m, 30, 880, 0.5); ducked, flat = self.dir / "d.mp4", self.dir / "f.mp4"
        video.mix_music(v, m, ducked, narrated=True, level_lufs=-18.0, duck=True); video.mix_music(v, m, flat, narrated=True, level_lufs=-18.0, duck=False)
        self.assertLess(abs(level(ducked, 2.5, 1.5) - level(flat, 2.5, 1.5)), 1.5)                  # before the voice: the same
        self.assertLess(level(ducked, 5.4, 1.6), level(flat, 5.4, 1.6) - 3.0)                       # while the voice speaks: clearly lower
        self.assertLess(abs(level(ducked, 8.4, 0.5) - level(flat, 8.4, 0.5)), 2.0)                  # after: back

    def test_the_music_has_the_length_of_the_video_with_fades(self):
        v = self.silent_video(8); m = self.dir / "m.wav"; tone(m, 20, 440, 0.5); out = self.dir / "o.mp4"; video.mix_music(v, m, out, narrated=False, level_lufs=-16.0, duck=False)
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "csv=p=0", str(out)], capture_output=True, text=True).stdout
        self.assertIn("audio", probe); self.assertIn("video", probe)
        dur = {l.split(",")[0]: float(l.split(",")[1]) for l in probe.split() if "," in l}; self.assertAlmostEqual(dur["audio"], dur["video"], delta=0.3)
        self.assertLess(level(out, 0.0, 0.3), level(out, 3.0, 1.0)); self.assertLess(level(out, 7.6, 0.4), level(out, 3.0, 1.0))      # fade in and fade out

    def test_a_short_track_is_looped_to_fill_the_video(self):
        v = self.silent_video(8); m = self.dir / "m.wav"; tone(m, 3, 440, 0.5); out = self.dir / "o.mp4"; video.mix_music(v, m, out, narrated=False, level_lufs=-16.0, duck=False)
        self.assertGreater(level(out, 4.0, 1.5), -40)                                                # still sound after the 3 s track would have ended

    def test_the_picture_is_copied_untouched(self):
        v = self.silent_video(4); m = self.dir / "m.wav"; tone(m, 6, 440, 0.5); out = self.dir / "o.mp4"; video.mix_music(v, m, out, narrated=False, level_lufs=-16.0, duck=False)
        def vstream(p): return subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name,width,height,nb_frames", "-of", "csv=p=0", str(p)], capture_output=True, text=True).stdout.strip()
        self.assertEqual(vstream(v), vstream(out))


if __name__ == "__main__":
    unittest.main()
