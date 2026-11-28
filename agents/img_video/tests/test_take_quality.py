"""[director] take_quality (the default): natural-pace motion wording, every picture shows the photographed subjects' faces (checked, redrawn), clips at the [takes] size/steps/LoRAs, no slowed clips.
take_quality = false is the old director: its own [wan] values and the plain motion wording."""
import copy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import comfy, config, director, guard, llm, pipeline, verify, video, wan
from img_video.jobs import Job

from test_director_cast import ONE, make_fake

CFG, CAPS = config.load()
CFG["director"] = dict(CFG["director"], assets=False)      # these tests pin the long-per-shot-prompt path; test_filmset covers the asset path ([director] assets, shipped on)


def plain():
    c = copy.deepcopy(CFG); c["director"]["take_quality"] = False; return c


class Settings(unittest.TestCase):
    def test_a_clip_gets_the_take_settings_and_the_old_director_keeps_its_own(self):
        c, size = video.wan_settings(CFG, CAPS, "16:9", (576, 320))
        self.assertEqual(size, (CFG["takes"]["wan_width"], CFG["takes"]["wan_height"])); self.assertEqual(c["wan"]["lora_hi"], CFG["takes"]["lora_hi"])
        self.assertEqual(c["wan"]["steps"], CFG["takes"]["wan_steps"]); self.assertEqual(c["wan"]["lora_hi_strength"], CFG["takes"]["hi_lora_strength"])
        self.assertEqual(CFG["wan"]["lora_hi"], config.load()[0]["wan"]["lora_hi"])                      # the shipped config is untouched: the clip settings are a copy
        old = plain(); c, size = video.wan_settings(old, CAPS, "16:9", (576, 320)); self.assertEqual(size, (576, 320)); self.assertIs(c, old)


class Writer(unittest.TestCase):
    def run_direct(self, cfg, n=3):
        seen = []; fake = make_fake(ONE, [["harry"]] * n, seen)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
            job = Job.create(d, {"query": "q", "count": n, "aspect": "16:9", "video": True})
            job.write("plan.json", {"count": n, "needs_web": False, "research_questions": [], "tone": "mysterious", "narrated": True}); job.write("research.json", [])
            director.direct(job, cfg, CAPS); return job.read("items.json"), seen

    def test_the_take_wording_is_asked_for_and_the_old_director_has_neither(self):
        _, seen = self.run_direct(CFG); shots = [u for s, u in seen if "ONE shot" in s]
        self.assertTrue(all(director.SHOT_MOTION_NATURAL in u and director.COLORS_NOT_CLOTHES[1] in u for u in shots))
        _, seen = self.run_direct(plain())
        self.assertFalse(any(director.SHOT_MOTION_NATURAL in u or director.COLORS_NOT_CLOTHES[1] in u for s, u in seen))


class TakeStart(unittest.TestCase):
    CAST = [{"id": "me", "name": "Husband", "photo": True, "kind": "person"}, {"id": "leo", "name": "Leo", "photo": True, "kind": "animal"},
            {"id": "car", "name": "the red car", "photo": True, "kind": "object"}, {"id": "harry", "name": "Harry", "photo": False}]

    def test_each_photographed_subject_must_show_what_identifies_it_by_kind(self):
        note, facing = director.take_start(self.CAST, ["me", "leo", "car", "harry"])
        self.assertEqual(facing, [{"name": "Husband", "part": "face"}, {"name": "Leo", "part": "head and face"}, {"name": "the red car", "part": "recognisable front side"}])
        self.assertIn("never from behind", note); self.assertNotIn("Harry", note)
        self.assertEqual(director.take_start(self.CAST, ["harry"]), ("", []))

    def test_the_picture_check_asks_about_facing_only_when_told_and_a_back_view_fails(self):
        asked = []
        def ask(c, png, q, max_tokens=200, json_mode=True): asked.append(q); return '{"place_ok": true, "counts": {}, "facing_ok": false}'
        with mock.patch.object(verify.llm, "ask_about_image", ask):
            ok, problems = verify.check_picture({}, b"png", {"place": "a Paris street", "facing": [{"name": "Husband", "part": "face"}]})
            self.assertFalse(ok); self.assertIn("seen from behind", problems[0]); self.assertIn("the face of Husband", asked[0])
            ok, _ = verify.check_picture({}, b"png", {"place": "a Paris street"}); self.assertTrue(ok); self.assertNotIn("facing_ok", asked[1])


class CheckRedraws(unittest.TestCase):
    def test_take_quality_redraws_twice_and_keeps_the_draw_with_fewest_problems(self):
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 1, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 1, "needs_web": False, "research_questions": [], "tone": "x", "narrated": False})
            job.write("direction.json", {"style_line": "S"}); job.write("items.json", {"title": "T", "items": [{"topic": "a", "caption": "c", "image_prompt": "p1", "refs": [1], "expect": {"place": "Paris"}}]})
            n = iter([b"draw1", b"draw2", b"draw3"]); answers = iter([(False, ["x", "y"]), (False, ["x"]), (False, ["x", "y"])])
            with mock.patch.object(comfy, "preflight"), mock.patch.object(comfy, "wait_until_free"), mock.patch.object(comfy, "backend", return_value="qwen-image-21"), mock.patch.object(comfy, "upload", return_value="r"), \
                 mock.patch.object(comfy, "generate_image", lambda *a, **k: (next(n), 0.1)), mock.patch.object(verify, "check_picture", lambda *a, **k: next(answers)), mock.patch.object(guard, "LOCK", Path(d) / "gpu.lock"), \
                 mock.patch.object(Job, "reference_paths", lambda self: [Path(d) / "p.jpg"]):
                (Path(d) / "p.jpg").write_bytes(b"jpg"); pipeline.images(job, CFG, CAPS)
            self.assertEqual((job.dir / "images" / "01.png").read_bytes(), b"draw2")


class Clips(unittest.TestCase):
    def animate(self, cfg, shots=2):
        d = self.enterContext(tempfile.TemporaryDirectory())                      # the job folder must outlive the call: the assertions read what it wrote
        job = Job.create(d, {"query": "q", "count": shots, "aspect": "16:9", "video": True}); vd = video.vdir(job)
        job.write("video/storyboard.json", {"wan": [576, 320], "shots": [{"i": i, "image": f"{i}.png", "motion": f"m{i}"} for i in range(1, shots + 1)]})
        batched = []
        def animate(c, caps, shots, size, tag, out_for, log): batched.append(([s["i"] for s in shots], size, c["wan"]["steps"], c["wan"].get("lora_hi"), tag)); [Path(out_for(s["i"])).write_bytes(b"v") for s in shots]; return {"total": 1}
        with mock.patch.object(wan, "animate", animate): video._clips(job, cfg, CAPS)
        return batched, job, vd

    def test_every_shot_is_its_own_clip_in_one_batch_at_the_take_settings(self):
        batched, job, _ = self.animate(CFG)
        self.assertEqual(len(batched), 1); ids, size, steps, lora, tag = batched[0]
        self.assertEqual(ids, [1, 2]); self.assertEqual(size, (CFG["takes"]["wan_width"], CFG["takes"]["wan_height"])); self.assertEqual(steps, CFG["takes"]["wan_steps"]); self.assertEqual(lora, CFG["takes"]["lora_hi"])
        self.assertEqual(tag, job.id[-12:].replace("-", ""))
        self.assertEqual(job.read("video/takes.json"), {"groups": [[1], [2]], "skip": 0})               # singleton takes: the assembly reads this file

    def test_the_old_director_keeps_the_storyboard_size_and_writes_no_takes_file(self):
        batched, job, vd = self.animate(plain())
        ids, size, steps, lora, tag = batched[0]
        self.assertEqual((size, steps, lora), ((576, 320), CFG["wan"]["steps"], CFG["wan"]["lora_hi"])); self.assertEqual(tag, job.id[-14:].replace("-", ""))
        self.assertFalse((vd / "takes.json").is_file()); self.assertTrue((vd / "clips_timing.json").is_file())


def clip(path, frames=81, fps=16, color="red"):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=160x96:r={fps}", "-frames:v", str(frames), "-pix_fmt", "yuv420p", str(path)], check=True)


def wav(path, seconds):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=300:duration={seconds}", "-ar", "24000", str(path)], check=True)


class Assembly(unittest.TestCase):
    def test_nothing_is_slowed_down_and_the_lines_keep_to_their_shots(self):
        if not __import__("shutil").which("ffmpeg"): self.skipTest("ffmpeg missing")
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 3, "aspect": "16:9", "video": True}); vd = video.vdir(job)
            for i, c in ((1, "red"), (2, "green"), (3, "blue")): clip(vd / f"clip{i}.mp4", color=c)
            wav(vd / "say1.wav", 2.0); wav(vd / "say3.wav", 2.0)
            job.write("video/takes.json", {"groups": [[1], [2], [3]], "skip": 0})
            job.write("video/storyboard.json", {"title": "T", "narrated": True, "out": [320, 192], "shots": [{"i": 1, "narration": "a"}, {"i": 2, "narration": ""}, {"i": 3, "narration": "c"}]})
            video.assemble(job, CFG, CAPS); r = job.read("video.json")
            xf = CAPS["padding"]["crossfade_seconds"]; want = 3 * (81 / 16) - 2 * xf                    # three clips at their own speed, joined by the crossfades
            self.assertAlmostEqual(r["seconds"], want, delta=0.3); self.assertEqual(r["takes"], [[1], [2], [3]]); self.assertEqual(r["cut_lines"], [])
            streams = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", r["path"]]).decode().split()
            self.assertEqual(sorted(streams), ["audio", "video"])


if __name__ == "__main__":
    unittest.main()
