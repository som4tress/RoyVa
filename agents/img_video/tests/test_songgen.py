"""A song made per video by the ACE-Step service on the box (scripts/remote/acestep-service): the agent's client, the fallback to the local library, the box-side service's request rules, and the planner's lyrics field.
The service is the owner's working `song` / `library` code (acestep-remote.sh) behind a small HTTP door: one request at a time, refused when the GPU has no room, the model freed after every song."""
import copy
import importlib.util
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from img_video import music, songgen, takes
from test_director_cast import CAPS, CFG

SERVICE = Path(__file__).resolve().parents[3] / "scripts" / "remote" / "acestep-service" / "service.py"


def service():
    spec = importlib.util.spec_from_file_location("ace_service_under_test", SERVICE); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m


def cfg_with(**music):
    c = copy.deepcopy(CFG); c.setdefault("music", {}).update(music); c["comfy"] = {**c["comfy"], "url": "http://box.local:8188"}; return c


class Resp(io.BytesIO):
    def __init__(self, data, status=200): super().__init__(data); self.status = status
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def getcode(self): return self.status


class Client(unittest.TestCase):
    def test_the_service_address_is_the_comfy_host_with_the_service_port_unless_set(self):
        self.assertEqual(songgen.base_url(cfg_with(service_url="", service_port=8199)), "http://box.local:8199"); self.assertEqual(songgen.base_url(cfg_with(service_url="http://x:1/")), "http://x:1")

    def test_a_song_request_carries_the_prompt_the_length_the_token_and_returns_the_audio(self):
        seen = {}
        def urlopen(req, timeout=0): seen["url"] = req.full_url; seen["body"] = json.loads(req.data); seen["token"] = req.get_header("X-token"); seen["timeout"] = timeout; return Resp(b"RIFFwav")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(songgen.urllib.request, "urlopen", urlopen):
            dst = Path(d) / "song.wav"; out = songgen.generate(cfg_with(service_token="tok", service_timeout=111), "romantic sitar", "", 34, dst); self.assertEqual(out.read_bytes(), b"RIFFwav")
        self.assertTrue(seen["url"].endswith(":8199/generate")); self.assertEqual(seen["body"]["caption"], "romantic sitar"); self.assertEqual(seen["body"]["seconds"], 34); self.assertEqual(seen["token"], "tok"); self.assertEqual(seen["timeout"], 111)

    def test_a_busy_gpu_a_dead_service_and_garbage_are_clean_errors_not_crashes(self):
        for exc in (urllib.error.HTTPError("u", 409, "busy", {}, io.BytesIO(b'{"error": "gpu_busy"}')), urllib.error.URLError("refused"), TimeoutError("slow")):
            with tempfile.TemporaryDirectory() as d, mock.patch.object(songgen.urllib.request, "urlopen", side_effect=exc):
                with self.assertRaises(songgen.SongError): songgen.generate(cfg_with(), "x", "", 20, Path(d) / "s.wav")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(songgen.urllib.request, "urlopen", return_value=Resp(b"")):
            with self.assertRaises(songgen.SongError): songgen.generate(cfg_with(), "x", "", 20, Path(d) / "s.wav")                     # an empty body is no song

    def test_lyrics_go_through_only_when_given(self):
        seen = {}
        def urlopen(req, timeout=0): seen["body"] = json.loads(req.data); return Resp(b"RIFFwav")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(songgen.urllib.request, "urlopen", urlopen):
            songgen.generate(cfg_with(), "c", "[Verse 1]\nla", 30, Path(d) / "s.wav"); self.assertIn("la", seen["body"]["lyrics"])
            songgen.generate(cfg_with(), "c", "", 30, Path(d) / "s.wav"); self.assertEqual(seen["body"]["lyrics"], "")


class Make(unittest.TestCase):
    def test_a_generated_track_is_used_when_the_service_answers(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(music.songgen, "generate", side_effect=lambda cfg, cap, lyr, sec, dst, **k: (Path(dst).write_bytes(b"x"), Path(dst))[1]):
            t = music.make(cfg_with(generate=True), "romantic Indian instrumental with sitar", "", 30, Path(d), lambda m: None)
            self.assertTrue(t["generated"]); self.assertTrue(Path(t["path"]).is_file())

    def test_the_prompt_is_the_mood_marked_instrumental_without_lyrics_and_with_vocals_with_them(self):
        seen = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(music.songgen, "generate", side_effect=lambda cfg, cap, lyr, sec, dst, **k: (seen.append((cap, lyr, sec)), Path(dst).write_bytes(b"x"), Path(dst))[2]):
            music.make(cfg_with(generate=True), "calm piano", "", 30, Path(d), lambda m: None); music.make(cfg_with(generate=True), "pop", "[Chorus]\nhey", 30, Path(d), lambda m: None)
        self.assertIn("instrumental", seen[0][0].lower()); self.assertEqual(seen[0][1], ""); self.assertNotIn("instrumental", seen[1][0].lower()); self.assertIn("hey", seen[1][1]); self.assertGreaterEqual(seen[0][2], 30)

    def test_when_the_service_fails_the_library_track_is_used_and_the_log_says_so(self):
        logs = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(music.songgen, "generate", side_effect=songgen.SongError("the GPU is busy")), mock.patch.object(takes, "pick_music", return_value={"id": "calm_ambient", "path": "/x/a.wav"}):
            t = music.make(cfg_with(generate=True), "calm", "", 30, Path(d), logs.append, fallback=lambda mood: takes.pick_music(CFG, mood))
        self.assertEqual(t["id"], "calm_ambient"); self.assertTrue(any("library" in m and "busy" in m for m in logs))

    def test_generation_switched_off_or_no_mood_never_calls_the_service(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(music.songgen, "generate") as g:
            self.assertIsNone(music.make(cfg_with(generate=True), None, "", 30, Path(d), lambda m: None)); music.make(cfg_with(generate=False), "calm", "", 30, Path(d), lambda m: None, fallback=lambda m: None); g.assert_not_called()


class Placement(unittest.TestCase):
    def test_the_song_is_made_at_the_start_of_the_locked_block_before_any_picture_or_clip(self):
        src = Path(takes.__file__).read_text(); i = src.index("with guard.gpu_lock(log=log):"); j = src.index("music.make(", i); k = src.index("comfy.generate_image(", i)
        self.assertLess(j, k); self.assertIn("not pictures_only", src[i:j + 200])

    def test_the_final_mix_uses_the_track_made_earlier_and_does_not_make_a_second_one(self):
        src = Path(takes.__file__).read_text(); self.assertEqual(src.count("music.make("), 1)


class Planner(unittest.TestCase):
    def norm(self, **kw): return takes.normalize({"takes": [{"picture": "a", "segments": 2}], "motions": ["m1", "m2"], **kw}, 10, CAPS, False)

    def test_lyrics_are_kept_cleaned_and_capped_when_the_video_has_no_narration(self):
        p = self.norm(music="pop", lyrics="[Verse 1]\n" + "la " * 600, narrated=False); self.assertTrue(p["lyrics"].startswith("[Verse 1]")); self.assertLessEqual(len(p["lyrics"]), 1200)

    def test_no_lyrics_or_anything_that_is_not_text_or_narration_present_means_instrumental(self):
        for bad in (None, 5, ["a"], "", "   "): self.assertEqual(self.norm(music="pop", lyrics=bad)["lyrics"], "")
        self.assertEqual(self.norm(music="pop", lyrics="[Chorus]\nhey", narrated=True, narrators=[{"id": "a", "label": "a", "gender": "male"}], lines=[{"speaker": "a", "emotion": "calm", "text": "hi"}] * 2)["lyrics"], "")

    def test_the_lyrics_follow_the_structure_of_the_song_the_owner_loved(self):
        low = takes.PLAN_ASK.lower()
        for w in ("[verse 1]", "[chorus]", "[verse 2]", "four short", "repeats", "ends on the"): self.assertIn(w, low)

    def test_the_music_style_is_asked_for_as_genre_instruments_and_tempo_with_a_catchy_chorus_when_sung(self):
        low = takes.PLAN_ASK.lower()
        for w in ("genre", "instruments", "tempo", "catchy chorus"): self.assertIn(w, low)

    def test_the_planner_is_asked_for_lyrics_only_when_a_sung_song_is_requested_in_neutral_words(self):
        low = takes.PLAN_ASK.lower(); self.assertIn("lyrics", low); self.assertIn("sung", low)
        for w in ("paris", "dog", "harry", "hogwarts", "indian", "news"): self.assertNotIn(w, low)


class ServiceRules(unittest.TestCase):
    def test_a_request_is_checked_and_normalised(self):
        s = service(); r = s.validate({"caption": " calm piano ", "lyrics": "", "seconds": 33.4, "seed": 5}); self.assertEqual((r["caption"], r["lyrics"], r["seconds"], r["seed"]), ("calm piano", "", 33, 5)); self.assertTrue(r["instrumental"])
        v = s.validate({"caption": "pop", "lyrics": "[Verse 1]\nla", "seconds": 40}); self.assertFalse(v["instrumental"])

    def test_bad_requests_are_refused(self):
        s = service()
        for bad in ({}, {"caption": ""}, {"caption": "x" * 501}, {"caption": "x", "seconds": 5}, {"caption": "x", "seconds": 1000}, {"caption": "x", "lyrics": "y" * 3001}, {"caption": "x", "seconds": "soon"}, [], None):
            with self.assertRaises(ValueError): s.validate(bad)

    def test_the_gpu_must_have_room_and_the_model_is_freed_after_every_song(self):
        s = service(); self.assertTrue(s.has_room(5000, 9000)); self.assertFalse(s.has_room(16300, 9000)); self.assertFalse(s.has_room(None, 9000))          # unknown usage: refuse, never guess
        src = SERVICE.read_text(); self.assertIn("empty_cache", src); self.assertIn("gc.collect", src)

    def test_a_local_service_keeps_the_models_loaded_and_skips_the_nvidia_only_gpu_check(self):
        s = service(); src = SERVICE.read_text()
        self.assertTrue(s.room_ok(None, 0)); self.assertTrue(s.room_ok(99999, 0))                                   # max 0 = the check is off (this machine's AMD GPU has no nvidia-smi and 96 GB)
        self.assertFalse(s.room_ok(None, 9000)); self.assertFalse(s.room_ok(16000, 9000)); self.assertTrue(s.room_ok(5000, 9000))     # the 3090 rules are unchanged
        self.assertIn("ACE_KEEP_LOADED", src); self.assertIn("_MODELS", src)

    def test_an_empty_token_file_means_no_token_is_needed_only_on_localhost_binding(self):
        s = service(); self.assertTrue(s.token_ok("abc", "abc")); self.assertFalse(s.token_ok("", "x"))               # still never open by accident
        self.assertIn("ACE_HOST", SERVICE.read_text())

    def test_the_token_is_required_and_the_service_imports_no_gpu_library_at_import_time(self):
        s = service(); self.assertTrue(s.token_ok("abc", "abc")); self.assertFalse(s.token_ok("abc", "x")); self.assertFalse(s.token_ok("abc", None)); self.assertFalse(s.token_ok("", ""))
        head = SERVICE.read_text().split("def generate_audio")[0]; self.assertNotIn("import torch", head)


if __name__ == "__main__": unittest.main()
