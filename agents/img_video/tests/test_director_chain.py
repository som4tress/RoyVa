"""[director] chain: shots the writer marks as continuing the one before are chained into one take (no picture of their own, clips chained, no slow-down). Off (the default) leaves every stage as it was."""
import copy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import comfy, config, director, guard, llm, pipeline, takes, video, wan
from img_video.jobs import Job

from test_director_cast import ONE, make_fake

CFG, CAPS = config.load()
CFG["director"] = dict(CFG["director"], chain="off")      # these tests start from the baseline (chain off); the live config chains since 2026-11-26


def on(mode="auto"):
    c = copy.deepcopy(CFG); c.setdefault("director", {})["chain"] = mode; return c


class Switch(unittest.TestCase):
    def test_off_by_default_and_a_wrong_value_is_refused(self):
        self.assertEqual(video.chain_setting(CFG), "off"); self.assertFalse(video.chained(CFG)); self.assertTrue(video.chained(on()))
        with self.assertRaises(ValueError): video.chain_setting(on("fast"))

    def test_takes_are_runs_of_continuing_shots_up_to_the_cap(self):
        self.assertEqual(video.take_groups([None, True, True, None, True]), [[1, 2, 3], [4, 5]])
        self.assertEqual(video.take_groups([False] * 3), [[1], [2], [3]])
        self.assertEqual([len(g) for g in video.take_groups([None] + [True] * 9)], [video.MAX_TAKE, 2])

    def test_flags_are_kept_only_on_a_later_shot_with_the_same_characters(self):
        sl = [{"characters": ["a"], "continues": True}, {"characters": ["a"], "continues": True}, {"characters": ["a", "b"], "continues": True}, {"characters": ["b", "a"], "continues": True}, {"characters": ["b", "a"], "continues": "yes"}]
        director.mark_continues(sl, True); self.assertEqual([bool(x.get("continues")) for x in sl], [False, True, False, True, False])
        sl = [{"characters": []}, {"characters": [], "continues": True}]; director.mark_continues(sl, False); self.assertNotIn("continues", sl[1])

    def test_a_chained_clip_gets_the_take_settings(self):
        c, size = video.wan_settings(on(), CAPS, "16:9", (576, 320)); self.assertEqual(size, tuple(CFG["takes"]["wan_sizes"]["16:9"])); self.assertEqual(c["wan"]["lora_hi"], CFG["takes"]["lora_hi"])
        old = copy.deepcopy(CFG); old["director"]["take_quality"] = False
        c, size = video.wan_settings(old, CAPS, "16:9", (576, 320)); self.assertEqual(size, (576, 320)); self.assertIs(c, old)
        c, size = video.wan_settings(CFG, CAPS, "16:9", (576, 320)); self.assertEqual(size, tuple(CFG["takes"]["wan_sizes"]["16:9"]))       # default: take quality without chaining


class Director(unittest.TestCase):
    def run_direct(self, cfg, flags):
        seen = []; base = make_fake(ONE, [["harry"]] * len(flags), seen)
        def fake(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
            o = base(c, system, user, temperature, max_tokens, check, attempts)
            if "before anything is drawn. First" in system: o = dict(o, shot_list=[dict(x, continues=f) for x, f in zip(o["shot_list"], flags)])
            return o
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", fake):
            n = len(flags); job = Job.create(d, {"query": "q", "count": n, "aspect": "16:9", "video": True})
            job.write("plan.json", {"count": n, "needs_web": False, "research_questions": [], "tone": "mysterious", "narrated": True}); job.write("research.json", [])
            director.direct(job, cfg, CAPS); return job.read("items.json"), seen

    def test_with_chaining_on_the_writer_is_asked_and_a_continuing_shot_has_no_picture_of_its_own(self):
        items, seen = self.run_direct(on(), [False, True, False])
        an = [u for s, u in seen if "before anything is drawn. First" in s][0]; shots = [u for s, u in seen if "ONE shot" in s]
        self.assertIn(director.CONTINUES_FIELD, an); self.assertIn(director.SHOT_MOTION_NATURAL, shots[0]); self.assertNotIn("gentle", shots[0])
        self.assertEqual([director.CONTINUES_SHOT in u for u in shots], [False, True, False])
        self.assertEqual([bool(x.get("continues")) for x in items["items"]], [False, True, False])

    def test_with_chaining_off_nothing_is_chained_but_the_take_wording_stays_and_the_old_director_has_neither(self):
        items, seen = self.run_direct(CFG, [False, True, False]); shots = [u for s, u in seen if "ONE shot" in s]
        self.assertFalse(any(director.CONTINUES_FIELD in u or director.CONTINUES_SHOT in u for s, u in seen)); self.assertFalse(any(x.get("continues") for x in items["items"]))
        self.assertTrue(all(director.SHOT_MOTION_NATURAL in u and director.COLORS_NOT_CLOTHES[1] in u for u in shots))
        old = copy.deepcopy(CFG); old["director"]["take_quality"] = False; items, seen = self.run_direct(old, [False, True, False])
        self.assertFalse(any(director.CONTINUES_FIELD in u or director.CONTINUES_SHOT in u or director.SHOT_MOTION_NATURAL in u or director.COLORS_NOT_CLOTHES[1] in u for s, u in seen))


class ClipSizePerAspect(unittest.TestCase):
    def test_each_aspect_ratio_gets_its_own_clip_size(self):
        self.assertEqual(video.wan_settings(CFG, CAPS, "16:9", (576, 320))[1], (704, 400)); self.assertEqual(video.wan_settings(CFG, CAPS, "9:16", (320, 576))[1], (400, 704))
        self.assertEqual(video.wan_settings(CFG, CAPS, "1:1", (432, 432))[1], (528, 528))


class TakeQualityWithoutChaining(unittest.TestCase):
    def test_every_shot_is_a_single_clip_at_the_take_settings_and_the_video_is_never_slowed(self):
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True}); vd = video.vdir(job)
            job.write("video/storyboard.json", {"wan": [576, 320], "shots": [{"i": 1, "image": "a.png", "motion": "m1"}, {"i": 2, "image": "b.png", "motion": "m2", "continues": True}]})
            batched = []
            def animate(c, caps, shots, size, tag, out_for, log): batched.append(([s["i"] for s in shots], size)); [Path(out_for(s["i"])).write_bytes(b"v") for s in shots]; return {"total": 1}
            with mock.patch.object(wan, "animate", animate): video._clips(job, CFG, CAPS)          # chain off: a stray flag chains nothing
            self.assertEqual(batched, [([1, 2], tuple(CFG["takes"]["wan_sizes"]["16:9"]))]); self.assertEqual(job.read("video/takes.json"), {"groups": [[1], [2]], "skip": 0})
        self.assertTrue(video.take_quality(CFG)); self.assertFalse(video.chained(CFG))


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
        from img_video import verify
        with mock.patch.object(verify.llm, "ask_about_image", ask):
            ok, problems = verify.check_picture({}, b"png", {"place": "a Paris street", "facing": [{"name": "Husband", "part": "face"}]})
            self.assertFalse(ok); self.assertIn("seen from behind", problems[0]); self.assertIn("the face of Husband", asked[0])
            ok, _ = verify.check_picture({}, b"png", {"place": "a Paris street"}); self.assertTrue(ok); self.assertNotIn("facing_ok", asked[1])


class Pictures(unittest.TestCase):
    def test_a_continuing_shot_copies_the_picture_before_it_and_is_not_drawn(self):
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 3, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 3, "needs_web": False, "research_questions": [], "tone": "x", "narrated": False})
            job.write("direction.json", {"style_line": "S"}); job.write("items.json", {"title": "T", "items": [{"topic": "a", "caption": "c", "image_prompt": "p1"}, {"topic": "b", "caption": "c", "image_prompt": "p2", "continues": True}, {"topic": "c", "caption": "c", "image_prompt": "p3"}]})
            drawn = []
            def gen(base, c, prompt, w, h, seed, **k): drawn.append(prompt); return prompt.encode(), 0.1
            with mock.patch.object(comfy, "preflight"), mock.patch.object(comfy, "wait_until_free"), mock.patch.object(comfy, "generate_image", gen), mock.patch.object(guard, "LOCK", Path(d) / "gpu.lock"):
                pipeline.images(job, CFG, CAPS)
            self.assertEqual(len(drawn), 2); im = job.dir / "images"; self.assertEqual((im / "02.png").read_bytes(), (im / "01.png").read_bytes())


class CheckRedraws(unittest.TestCase):
    def test_take_quality_redraws_twice_and_keeps_the_draw_with_fewest_problems(self):
        from img_video import verify
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 1, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 1, "needs_web": False, "research_questions": [], "tone": "x", "narrated": False})
            job.write("direction.json", {"style_line": "S"}); job.write("items.json", {"title": "T", "items": [{"topic": "a", "caption": "c", "image_prompt": "p1", "refs": [1], "expect": {"place": "Paris"}}]})
            n = iter([b"draw1", b"draw2", b"draw3"]); answers = iter([(False, ["x", "y"]), (False, ["x"]), (False, ["x", "y"])])
            with mock.patch.object(comfy, "preflight"), mock.patch.object(comfy, "wait_until_free"), mock.patch.object(comfy, "backend", return_value="qwen-image-21"), mock.patch.object(comfy, "upload", return_value="r"), \
                 mock.patch.object(comfy, "generate_image", lambda *a, **k: (next(n), 0.1)), mock.patch.object(verify, "check_picture", lambda *a, **k: next(answers)), mock.patch.object(guard, "LOCK", Path(d) / "gpu.lock"), \
                 mock.patch.object(Job, "reference_paths", lambda self: [Path(d) / "p.jpg"]):
                (Path(d) / "p.jpg").write_bytes(b"jpg"); pipeline.images(job, CFG, CAPS)
            self.assertEqual((job.dir / "images" / "01.png").read_bytes(), b"draw2")


class PipelinedChecks(unittest.TestCase):
    def test_the_next_picture_is_drawn_while_the_previous_one_is_checked_and_a_failure_is_redrawn_after(self):
        from img_video import verify
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 2, "needs_web": False, "research_questions": [], "tone": "x", "narrated": False})
            job.write("direction.json", {"style_line": "S"}); job.write("items.json", {"title": "T", "items": [{"topic": "a", "caption": "c", "image_prompt": "p1", "refs": [1], "expect": {"place": "Paris"}}, {"topic": "b", "caption": "c", "image_prompt": "p2", "refs": [1], "expect": {"place": "Paris"}}]})
            order = []; verdict = {b"p1#0": (False, ["back view"]), b"p1#1": (True, []), b"p2#0": (True, [])}; k = {}
            def gen(base, c, prompt, w, h, seed, **kw):
                key = prompt.split(",")[0]; n = k.get(key, 0); k[key] = n + 1; order.append(f"{key}#{n}"); return f"{key}#{n}".encode(), 0.1
            with mock.patch.object(comfy, "preflight"), mock.patch.object(comfy, "wait_until_free"), mock.patch.object(comfy, "backend", return_value="qwen-image-21"), mock.patch.object(comfy, "upload", return_value="r"), \
                 mock.patch.object(comfy, "generate_image", gen), mock.patch.object(verify, "check_picture", lambda c, png, e: verdict[png]), mock.patch.object(guard, "LOCK", Path(d) / "gpu.lock"), \
                 mock.patch.object(Job, "reference_paths", lambda self: [Path(d) / "p.jpg"]):
                (Path(d) / "p.jpg").write_bytes(b"jpg"); pipeline.images(job, CFG, CAPS)
            self.assertEqual(order, ["p1#0", "p2#0", "p1#1"]); self.assertEqual((job.dir / "images" / "01.png").read_bytes(), b"p1#1"); self.assertEqual((job.dir / "images" / "02.png").read_bytes(), b"p2#0")
            self.assertEqual([t["ok"] for t in job.read("verify.json")["1"]], [False, True])


class Stitching(unittest.TestCase):
    def test_every_clip_plays_in_full_so_the_video_keeps_its_length_and_no_line_runs_over(self):
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 3, "aspect": "16:9", "video": True}); vd = video.vdir(job)
            for i, c in ((1, "red"), (2, "green"), (3, "blue")): clip(vd / f"clip{i}.mp4", color=c)
            wav(vd / "say1.wav", 3.0); wav(vd / "say2.wav", 2.5); wav(vd / "say3.wav", 3.5)
            job.write("video/takes.json", {"groups": [[1], [2], [3]], "skip": 0})
            job.write("video/storyboard.json", {"title": "T", "narrated": True, "out": [320, 192], "shots": [{"i": 1, "narration": "a"}, {"i": 2, "narration": "b"}, {"i": 3, "narration": "c"}]})
            video.assemble(job, CFG, CAPS); r = job.read("video.json")
            lead, gap, xf = CAPS["padding"]["lead_seconds"], video.STITCH_GAP, CAPS["padding"]["crossfade_seconds"]
            want = 3 * 81 / 16 - 2 * xf                                                    # 3 full clips (lines 3.0 / 2.5 / 3.5 s fitted into them), not cut to the lines: a 60 s request stays 60 s
            self.assertAlmostEqual(r["seconds"], want, delta=0.35); self.assertEqual(r["cut_lines"], [])


def clip(path, seconds_frames=81, fps=16, color="red"):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=160x96:r={fps}", "-frames:v", str(seconds_frames), "-pix_fmt", "yuv420p", str(path)], check=True)


def wav(path, seconds):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=300:duration={seconds}", "-ar", "24000", str(path)], check=True)


class Clips(unittest.TestCase):
    def test_singles_go_in_one_batch_and_takes_are_chained_from_their_first_picture(self):
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 4, "aspect": "16:9", "video": True}); vd = video.vdir(job)
            job.write("video/storyboard.json", {"wan": [576, 320], "shots": [{"i": 1, "image": "a.png", "motion": "m1"}, {"i": 2, "image": "a.png", "motion": "m2", "continues": True}, {"i": 3, "image": "c.png", "motion": "m3"}, {"i": 4, "image": "d.png", "motion": "m4"}]})
            batched, chained = [], []
            def animate(c, caps, shots, size, tag, out_for, log): batched.append(([s["i"] for s in shots], size)); [Path(out_for(s["i"])).write_bytes(b"v") for s in shots]; return {"total": 1}
            def chain(c, caps, plan, first, dd, log, tag="", aspect="", mode=None, on_clip=None):
                chained.append((plan, {t: Path(p).name for t, p in first.items()}, mode)); out = takes.Clips({0: []}); out.skip = 5
                for k in range(plan["takes"][0]["segments"]): p = Path(dd) / f"c{k}.mp4"; p.write_bytes(f"clip{k}".encode()); out[0].append(p)
                return out
            with mock.patch.object(wan, "animate", animate), mock.patch.object(takes, "chain", chain): video._clips(job, on(), CAPS)
            self.assertEqual(batched, [([3, 4], tuple(CFG["takes"]["wan_sizes"]["16:9"]))])
            self.assertEqual(chained[0][0], {"takes": [{"segments": 2}], "motions": ["m1", "m2"]}); self.assertEqual(chained[0][1], {0: "a.png"}); self.assertEqual(chained[0][2], "auto")
            self.assertEqual((vd / "clip2.mp4").read_bytes(), b"clip1"); self.assertEqual(job.read("video/takes.json"), {"groups": [[1, 2], [3], [4]], "skip": 5})


class Assembly(unittest.TestCase):
    def test_a_take_is_one_piece_without_slow_down_and_lines_keep_to_their_shots(self):
        with tempfile.TemporaryDirectory() as d:
            job = Job.create(d, {"query": "q", "count": 3, "aspect": "16:9", "video": True}); vd = video.vdir(job)
            for i, c in ((1, "red"), (2, "green"), (3, "blue")): clip(vd / f"clip{i}.mp4", color=c)
            wav(vd / "say1.wav", 2.0); wav(vd / "say3.wav", 2.0)
            job.write("video/takes.json", {"groups": [[1, 2], [3]], "skip": 5})
            job.write("video/storyboard.json", {"title": "T", "narrated": True, "out": [320, 192], "shots": [{"i": 1, "narration": "a"}, {"i": 2, "narration": ""}, {"i": 3, "narration": "c"}]})
            video.assemble(job, on(), CAPS); r = job.read("video.json")
            v, xf = CAPS["video"], CAPS["padding"]["crossfade_seconds"]; want = (81 + 76) / 16 + 81 / 16 - xf        # every clip plays in full: a line is fitted to its clip, the video keeps its length
            self.assertAlmostEqual(r["seconds"], want, delta=0.3); self.assertEqual(r["takes"], [[1, 2], [3]]); self.assertTrue(r["chained"]); self.assertEqual(r["cut_lines"], [])
            streams = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", r["path"]]).decode().split()
            self.assertEqual(sorted(streams), ["audio", "video"])


if __name__ == "__main__":
    unittest.main()


class LineFrames(unittest.TestCase):
    def test_a_clip_is_rendered_only_as_long_as_its_line_needs_in_wans_4n_plus_1_frames(self):
        short, long_ = video.line_frames(CAPS, "A short line."), video.line_frames(CAPS, "word " * 40)
        self.assertEqual((short - 1) % 4, 0); self.assertGreaterEqual(short, 33); self.assertEqual(long_, CAPS["video"]["frames"]); self.assertLess(short, long_)
        mid = "The Eiffel Tower took two years to build."; self.assertGreater(video.line_frames(CAPS, mid, lead=1.0), video.line_frames(CAPS, mid))

    def test_each_shot_of_a_batch_carries_its_own_length(self):
        g = wan.hi_workflow(CFG["wan"], [{"prompt": "a", "image_name": "a.png", "seed": 1, "frames": 41}, {"prompt": "b", "image_name": "b.png", "seed": 2}], 704, 400, 81)
        self.assertEqual((g["1200"]["inputs"]["length"], g["1201"]["inputs"]["length"]), (41, 81))
