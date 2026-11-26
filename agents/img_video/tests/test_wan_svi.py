"""wan_svi (experimental SVI chain): graph wiring only, no server. wan.py itself is untouched and pinned by its own tests."""
import unittest

from img_video import config, wan_svi

CFG, CAPS = config.load(); W = CFG["wan"]; SH = {"prompt": "p", "image_name": "a.png", "seed": 3}


class Graphs(unittest.TestCase):
    def test_first_clip_has_no_previous_latent(self):
        g = wan_svi.hi_graph(W, SH, 832, 480, 81, 1, None); self.assertNotIn("prev_samples", g["1200"]["inputs"]); self.assertNotIn("1103", g)

    def test_later_clip_loads_the_previous_final_latent(self):
        for g in (wan_svi.hi_graph(W, SH, 832, 480, 81, 1, "p.latent"), wan_svi.lo_graph(W, SH, "h.latent", 832, 480, 81, 16, 1, "p.latent")):
            self.assertEqual(g["1103"]["inputs"]["latent"], "p.latent"); self.assertEqual(g["1200"]["inputs"]["prev_samples"], ["1103", 0])

    def test_the_anchor_is_always_the_given_picture_encoded_at_the_clip_size(self):
        g = wan_svi.hi_graph(W, SH, 832, 480, 81, 1, "p.latent")
        self.assertEqual(g["1100"]["inputs"]["image"], "a.png"); self.assertEqual((g["1101"]["inputs"]["width"], g["1101"]["inputs"]["height"]), (832, 480)); self.assertEqual(g["1200"]["inputs"]["anchor_samples"], ["1102", 0])

    def test_the_svi_lora_is_stacked_on_the_speed_lora_per_expert(self):
        h = wan_svi.hi_graph(W, SH, 832, 480, 81, 1, None); l = wan_svi.lo_graph(W, SH, "h", 832, 480, 81, 16, 1, None)
        self.assertEqual((h["20"]["inputs"]["lora_name"], h["21"]["inputs"]["lora_name"]), (W["lora_hi"], wan_svi.SVI_HI)); self.assertEqual(h["21"]["inputs"]["model"], ["20", 0]); self.assertEqual(h["9"]["inputs"]["model"], ["21", 0])
        self.assertEqual((l["20"]["inputs"]["lora_name"], l["21"]["inputs"]["lora_name"]), (W["lora_lo"], wan_svi.SVI_LO))

    def test_the_low_pass_saves_the_final_latent_and_the_video(self):
        l = wan_svi.lo_graph(W, SH, "h", 832, 480, 81, 16, 1, None); self.assertEqual(l["3200"]["inputs"]["samples"], ["3000", 0]); self.assertEqual(l["4000"]["inputs"]["samples"], ["3000", 0]); self.assertEqual(l["4200"]["class_type"], "SaveVideo")

    def test_the_director_path_graphs_are_unchanged(self):
        from img_video import wan
        g = wan.hi_workflow(W, [{"prompt": "p", "image_name": "a.png", "seed": 1}], 576, 320, 81); self.assertNotIn("21", g); self.assertEqual(g["1200"]["class_type"], "WanImageToVideo")


class Refresh(unittest.TestCase):
    def run_chain(self, refresh_every, n=7):
        from unittest import mock
        import tempfile
        from pathlib import Path
        uploads, shots = [], []
        def fake_upload(base, data, name): uploads.append(name); return name
        def fake_multi(base, wf, timeout, **k):
            if "1100" in wf and "2200" in wf: shots.append(wf["1100"]["inputs"]["image"])
            return ({"4200": b"v"}, {"2200": b"l", "3200": b"l"})
        with tempfile.TemporaryDirectory() as d, mock.patch.object(wan_svi.wan, "upload", fake_upload), mock.patch.object(wan_svi.wan, "run_multi", fake_multi), \
             mock.patch.object(wan_svi.comfy, "wait_until_free"), mock.patch.object(wan_svi, "check"), mock.patch.object(wan_svi, "last_frame", lambda s, t: (Path(t).write_bytes(b"png"), t)[1]):
            a = Path(d) / "a.png"; a.write_bytes(b"x"); wan_svi.chain(CFG, CAPS, a, ["m"] * n, Path(d) / "o", (832, 480), refresh_every=refresh_every)
        return shots

    def test_every_finished_clip_is_reported(self):
        got = []
        def fake_upload(base, data, name): return name
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d, mock.patch.object(wan_svi.wan, "upload", fake_upload), mock.patch.object(wan_svi.wan, "run_multi", lambda *a, **k: ({"4200": b"v"}, {"2200": b"l", "3200": b"l"})), \
             mock.patch.object(wan_svi.comfy, "wait_until_free"), mock.patch.object(wan_svi, "check"):
            a = Path(d) / "a.png"; a.write_bytes(b"x"); wan_svi.chain(CFG, CAPS, a, ["m"] * 3, Path(d) / "o", (832, 480), on_clip=got.append)
        self.assertEqual(got, [0, 1, 2])

    def test_no_refresh_keeps_the_original_anchor(self): self.assertEqual(set(self.run_chain(0)), {"svi_anchor.png"})

    def test_refresh_every_3_changes_the_anchor_at_clips_3_and_6(self):
        s = self.run_chain(3); self.assertEqual(s, ["svi_anchor.png"] * 3 + ["svi_anchor3.png"] * 3 + ["svi_anchor6.png"])


if __name__ == "__main__": unittest.main()


class SharedHelpers(unittest.TestCase):
    def test_a_chained_clip_gets_the_tempo_only_budget_and_takes_uses_the_shared_one(self):
        from img_video import takes, video
        self.assertLess(video.narration_budget(CAPS, [], tempo_only=True), video.narration_budget(CAPS, []))
        self.assertEqual(takes.budget(CAPS, ["female"]), video.narration_budget(CAPS, ["female"], tempo_only=True))

    def test_one_copy_of_each_join_helper(self):
        from img_video import takes, video
        self.assertIs(takes.line_starts, video.line_starts); self.assertIs(takes._join, video.overlap_join); self.assertIs(takes.last_frame, wan_svi.last_frame)

    def test_a_long_motion_is_cut_to_the_owner_limit_before_it_reaches_the_box(self):
        from unittest import mock
        sent = []
        def run_multi(base, wf, timeout): sent.append(wf["1000"]["inputs"]["text"]); return ({"4200": b"v"}, {"2200": b"l", "3200": b"l"})
        import tempfile, pathlib
        d = pathlib.Path(tempfile.mkdtemp()); a = d / "a.png"; a.write_bytes(b"x")
        with mock.patch.object(wan_svi, "check"), mock.patch.object(wan_svi.comfy, "wait_until_free"), mock.patch.object(wan_svi.wan, "upload", return_value="n"), mock.patch.object(wan_svi.wan, "run_multi", side_effect=run_multi):
            wan_svi.chain(CFG, CAPS, a, ["word " * 200], d, (832, 480))
        self.assertTrue(sent and all(len(s) <= 490 for s in sent))


class TorchCompile(unittest.TestCase):
    def test_the_compile_node_sits_between_the_speed_lora_and_the_sampler_only_when_switched_on(self):
        from img_video import wan
        g = wan._loaders(dict(W, torch_compile=True), "hi", 704, 400); self.assertEqual(g["22"]["class_type"], "TorchCompileModel"); self.assertEqual(g["9"]["inputs"]["model"], ["22", 0]); self.assertEqual(g["22"]["inputs"]["model"], ["20", 0])
        g = wan._loaders(W, "hi", 704, 400); self.assertNotIn("22", g); self.assertEqual(g["9"]["inputs"]["model"], ["20", 0])
