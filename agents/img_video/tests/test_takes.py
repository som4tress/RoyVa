"""Takes: a seamless video from a prompt. One picture per take (drawn from the prompt and any attached photos), then clips of about 5 s chained from the last frame of the previous clip, so a take has no cut at all;
a cut only where the plan starts a new take. Optional narration (one line per 5 s clip, any number of voices) and background music from the local library. Separate from the director path, which is untouched."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import config, llm, takes
from img_video.jobs import Job

CFG, CAPS = config.load()
RAW = {"takes": [{"picture": "A red dress dancer on a rooftop at sunset", "segments": 2}], "motions": ["She spins, the camera orbits", "She keeps dancing, the camera drifts back"], "narrated": False, "music": "upbeat latin"}


class Plan(unittest.TestCase):
    def test_the_number_of_clips_follows_the_length_and_every_clip_has_a_motion(self):
        p = takes.normalize(RAW, 20, CAPS, False); self.assertEqual(sum(t["segments"] for t in p["takes"]), 4); self.assertEqual(len(p["motions"]), 4); self.assertTrue(all(m.strip() for m in p["motions"]))
        p = takes.normalize(RAW, 10, CAPS, False); self.assertEqual((sum(t["segments"] for t in p["takes"]), len(p["motions"])), (2, 2))

    def test_a_length_is_rounded_to_whole_clips_at_least_one_and_at_most_the_limit(self):
        seg = takes.clip_seconds(CAPS)
        for s, n in ((1, 1), (5, 1), (7, 2), (30, 6)): self.assertEqual(sum(t["segments"] for t in takes.normalize(RAW, s, CAPS, False)["takes"]), n, s)
        self.assertLessEqual(sum(t["segments"] for t in takes.normalize(RAW, 10_000, CAPS, False)["takes"]), takes.MAX_SEGMENTS)
        self.assertAlmostEqual(seg, 81 / 16, 1)

    def test_at_most_three_takes_each_with_at_least_one_clip_and_no_empty_picture(self):
        raw = dict(RAW, takes=[{"picture": f"scene {i}", "segments": 1} for i in range(6)] + [{"picture": " ", "segments": 2}])
        p = takes.normalize(raw, 30, CAPS, False); self.assertLessEqual(len(p["takes"]), 3); self.assertTrue(all(t["segments"] >= 1 and t["picture"].strip() for t in p["takes"])); self.assertEqual(sum(t["segments"] for t in p["takes"]), 6)

    def test_a_plan_without_takes_gets_one_take_from_the_request(self):
        p = takes.normalize({}, 10, CAPS, False, fallback="Two cars racing"); self.assertEqual(len(p["takes"]), 1); self.assertIn("Two cars racing", p["takes"][0]["picture"]); self.assertEqual(len(p["motions"]), 2)

    def test_missing_or_extra_motions_are_fixed_not_fatal(self):
        short = takes.normalize(dict(RAW, motions=["only one"]), 20, CAPS, False); self.assertEqual(len(short["motions"]), 4); self.assertEqual(short["motions"][0], "only one")
        long = takes.normalize(dict(RAW, motions=[f"m{i}" for i in range(9)]), 10, CAPS, False); self.assertEqual(long["motions"], ["m0", "m1"])

    def test_narration_is_one_line_per_clip_only_when_narrated_and_cut_to_the_budget(self):
        lines = [{"text": "x" * 500}, {"text": "short line"}]
        p = takes.normalize(dict(RAW, narrated=True, lines=lines), 10, CAPS, False); self.assertTrue(p["narrated"]); self.assertEqual(len(p["lines"]), 2)
        self.assertLessEqual(len(p["lines"][0]["text"]), takes.budget(CAPS, [])); self.assertEqual(p["lines"][1]["text"], "short line")
        q = takes.normalize(dict(RAW, narrated=False, lines=lines), 10, CAPS, False); self.assertFalse(q["narrated"]); self.assertEqual(q["lines"], [])

    def test_several_voices_are_kept_with_their_speaker_and_a_third_in_a_row_is_not_needed(self):
        nars = [{"id": "a", "label": "Ana", "gender": "female"}, {"id": "b", "label": "Ben", "gender": "male"}]
        p = takes.normalize(dict(RAW, narrated=True, narrators=nars, lines=[{"speaker": "a", "text": "one"}, {"speaker": "zz", "text": "two"}]), 10, CAPS, False)
        self.assertEqual([x["id"] for x in p["narrators"]], ["a", "b"]); self.assertEqual([x["speaker"] for x in p["lines"]], ["a", "b"])           # an unknown speaker falls to the other voice

    def test_music_is_a_mood_or_nothing(self):
        self.assertEqual(takes.normalize(RAW, 10, CAPS, False)["music"], "upbeat latin"); self.assertIsNone(takes.normalize(dict(RAW, music=None), 10, CAPS, False)["music"]); self.assertIsNone(takes.normalize(dict(RAW, music=5), 10, CAPS, False)["music"])

    def test_the_planner_prompt_carries_the_request_the_length_and_the_photos_and_names_no_topic(self):
        seen = []
        def fake(c, system, user, temperature=0.4, max_tokens=2000, check=None, attempts=3): seen.append(user); return dict(RAW)
        with mock.patch.object(llm, "ask_json", fake): takes.plan(CFG, CAPS, "Two cars racing on a track with a rock song", 20, [{"number": 1, "look": "red coupe", "kind": "object"}])
        t = seen[0]; self.assertIn("Two cars racing on a track with a rock song", t); self.assertIn("20", t); self.assertIn("reference image 1", t); self.assertIn("red coupe", t)
        seen.clear()
        with mock.patch.object(llm, "ask_json", fake): takes.plan(CFG, CAPS, "q", 10, [], "Milpitas: 59F, cloudy")
        self.assertIn("Milpitas: 59F, cloudy", seen[0]); self.assertIn("invent no others", seen[0])
        low = takes.PLAN_ASK.lower()
        for w in ("dance", "race", "paris", "news", "weather", "leo", "harry", "couple"): self.assertNotIn(w, low)


class Wording(unittest.TestCase):
    def test_narration_is_asked_for_whenever_anyone_speaks(self):
        low = takes.PLAN_ASK.lower()
        for w in ("speaks", "banter", "presenter", "host", "explains", "commentary"): self.assertIn(w, low)

    def test_the_planner_is_told_to_keep_one_action_per_take_start_wide_and_avoid_acrobatics(self):
        low = takes.PLAN_ASK.lower()
        for w in ("same action", "full body", "mid-stride", "new take", "acrobatics", "close-up", "tracking"): self.assertIn(w, low)

    def test_the_place_is_to_be_described_by_recognisable_features_with_a_landmark_in_view(self):
        low = takes.PLAN_ASK.lower()
        for w in ("recognisable", "landmark", "in the distance"): self.assertIn(w, low)

    def test_a_named_person_or_character_is_described_by_the_features_that_make_them_recognisable(self):
        low = takes.PLAN_ASK.lower()
        for w in ("named", "recognisable", "accessories", "signature clothing"): self.assertIn(w, low)

    def test_the_new_rules_name_no_subject_place_or_genre(self):
        low = takes.PLAN_ASK.lower()
        for w in ("dog", "couple", "hogwarts", "harry", "news", "race", "dance", "stroll", "paris", "car ", "leo"): self.assertNotIn(w, low)

    def test_the_ask_still_formats(self):
        t = takes.PLAN_ASK.format(refs="", budget=100, seconds=30, clips=6); self.assertIn("30 seconds", t)
        for ph in ("{refs}", "{budget}", "{seconds}", "{clips}"): self.assertNotIn(ph, t)

    def test_a_line_that_is_too_long_is_cut_at_a_clause_not_in_the_middle_of_a_phrase(self):
        t = "Markets fall on AI fears; the Strait of Hormuz reopens after talks, and oil drops sharply"
        self.assertLessEqual(len(takes._cut(t, 60)), 60); self.assertEqual(takes._cut(t, 60), "Markets fall on AI fears")
        self.assertEqual(takes._cut("short", 60), "short"); self.assertEqual(takes._cut("one two three four five", 12), "one two")


class Chain(unittest.TestCase):
    def test_every_clip_after_the_first_of_a_take_starts_from_the_last_frame_of_the_previous_one(self):
        plan = takes.normalize({"takes": [{"picture": "a", "segments": 3}, {"picture": "b", "segments": 2}], "motions": ["m1", "m2", "m3", "m4", "m5"]}, 25, CAPS, False)
        sched = takes.schedule(plan)
        self.assertEqual([[(c["take"], c["seg"], c["motion"]) for c in rnd] for rnd in sched], [[(0, 0, "m1"), (1, 0, "m4")], [(0, 1, "m2"), (1, 1, "m5")], [(0, 2, "m3")]])      # one round per clip index across takes: model loads are shared

    def test_run_chains_through_the_models_and_extracts_the_last_frame(self):
        plan = takes.normalize({"takes": [{"picture": "a", "segments": 2}], "motions": ["m1", "m2"]}, 10, CAPS, False); calls = []
        with tempfile.TemporaryDirectory() as d:
            d = Path(d); (d / "take0.png").write_bytes(b"png")
            def animate(cfg, caps, shots, size, tag, out_for, log=None):
                calls.append([(s["image"], s["motion"]) for s in shots])
                for s in shots: out_for(s["i"]).write_bytes(b"mp4")
                return {"total": 1.0}
            def lastframe(src, dst): Path(dst).write_bytes(b"last"); return dst
            with mock.patch.object(takes.wan, "animate", side_effect=animate), mock.patch.object(takes, "last_frame", side_effect=lastframe):
                clips = takes.chain(CFG, CAPS, plan, {0: d / "take0.png"}, d, lambda m: None, mode="frame")
        self.assertEqual(len(calls), 2); self.assertEqual(calls[0], [(str(d / "take0.png"), "m1")]); self.assertTrue(calls[1][0][0].endswith("take0_seg0_last.png")); self.assertEqual(calls[1][0][1], "m2"); self.assertEqual(len(clips[0]), 2)

    def test_a_longer_chain_uses_the_wan_settings_of_the_takes_section_only(self):
        c = copy.deepcopy(CFG); c["takes"] = {"wan_width": 832, "wan_height": 480, "wan_steps": 4}; got = takes.wan_cfg(c, CAPS); self.assertEqual(got[0]["wan"]["steps"], 4); self.assertEqual(got[1], (832, 480)); self.assertEqual(CFG["wan"]["steps"], 3)
        bare = copy.deepcopy(CFG); bare.pop("takes", None); self.assertEqual(takes.wan_cfg(bare, CAPS)[0]["wan"]["steps"], CFG["wan"]["steps"])        # no [takes] section: the director path's settings


class ChainMode(unittest.TestCase):
    PLAN = {"takes": [{"picture": "a", "segments": 2}, {"picture": "b", "segments": 1}], "motions": ["m1", "m2", "m3"]}

    def plan(self): return takes.normalize(self.PLAN, 15, CAPS, False)

    def test_the_mode_is_the_argument_then_the_config_then_auto(self):
        c = copy.deepcopy(CFG); c["takes"] = {"chain": "frame"}
        self.assertEqual(takes.chain_mode(c, "svi"), "svi"); self.assertEqual(takes.chain_mode(c, None), "frame")
        bare = copy.deepcopy(CFG); bare.get("takes", {}).pop("chain", None); self.assertEqual(takes.chain_mode(bare, None), "auto")
        with self.assertRaises(ValueError): takes.chain_mode(CFG, "fast")

    def run_chain(self, mode, svi_ok=True, on_clip=None):
        plan = self.plan(); svi_calls, animate_calls, logs = [], [], []
        def svi_chain(cfg, caps, anchor, motions, out_dir, size, log=None, motion_count=1, tag="svi", seed=1000, refresh_every=0, prefix="clip", on_clip=None):
            svi_calls.append((str(anchor), list(motions), seed, tag, prefix))
            for k in range(len(motions)):
                if on_clip: on_clip(k)
            return [Path(out_dir) / f"{prefix}{k}.mp4" for k in range(len(motions))]
        def check(cfg, w):
            if not svi_ok: raise takes.comfy.ComfyError("node missing")
        def animate(cfg, caps, shots, size, tag, out_for, log=None):
            animate_calls.append(len(shots))
            for s in shots: out_for(s["i"]).write_bytes(b"mp4")
            return {}
        with tempfile.TemporaryDirectory() as d:
            d = Path(d); first = {0: d / "t0.png", 1: d / "t1.png"}
            for f in first.values(): f.write_bytes(b"png")
            with mock.patch.object(takes.wan_svi, "chain", svi_chain), mock.patch.object(takes.wan_svi, "check", check), mock.patch.object(takes.wan, "animate", animate), \
                 mock.patch.object(takes, "last_frame", lambda s, t: (Path(t).write_bytes(b"x"), t)[1]):
                clips = takes.chain(CFG, CAPS, plan, first, d, logs.append, mode=mode, on_clip=on_clip)
        return clips, svi_calls, animate_calls, logs

    def test_svi_runs_each_take_from_its_own_picture_with_its_own_motions_and_seed(self):
        clips, svi, anim, _ = self.run_chain("svi")
        self.assertEqual([(c[1], c[2] != 0) for c in svi], [(["m1", "m2"], True), (["m3"], True)]); self.assertTrue(svi[0][0].endswith("t0.png") and svi[1][0].endswith("t1.png"))
        self.assertNotEqual(svi[0][2], svi[1][2]); self.assertNotEqual(svi[0][3], svi[1][3]); self.assertEqual(anim, [])                  # no last-frame chaining at all
        self.assertEqual([len(clips[0]), len(clips[1])], [2, 1]); self.assertTrue(clips[0][0].name.startswith("clip_t0_s"))

    def test_every_finished_clip_is_reported_for_the_progress_bar_in_both_modes(self):
        seen = []
        t = ChainMode(); t.run_chain("svi", on_clip=lambda k=None: seen.append("svi")); self.assertEqual(len(seen), 3)
        seen.clear(); t.run_chain("frame", on_clip=lambda k=None: seen.append("frame")); self.assertEqual(len(seen), 3)

    def test_auto_uses_svi_when_the_box_has_it(self):
        _, svi, anim, _ = self.run_chain("auto"); self.assertEqual(len(svi), 2); self.assertEqual(anim, [])

    def test_auto_falls_back_to_the_last_frame_chain_and_says_so_when_svi_is_missing(self):
        clips, svi, anim, logs = self.run_chain("auto", svi_ok=False)
        self.assertEqual(svi, []); self.assertTrue(anim); self.assertTrue(any("last-frame" in m for m in logs)); self.assertEqual([len(clips[0]), len(clips[1])], [2, 1])

    def test_an_explicit_svi_with_no_svi_on_the_box_is_an_error_not_a_silent_fallback(self):
        with self.assertRaises(takes.comfy.ComfyError): self.run_chain("svi", svi_ok=False)

    def test_frame_never_touches_svi(self):
        _, svi, anim, _ = self.run_chain("frame"); self.assertEqual(svi, []); self.assertTrue(anim)


class Length(unittest.TestCase):
    """The length comes from the request text (the director planner reads it), else the caller's, else 30 s; the takes path caps it at its own maximum."""
    def test_the_stated_length_wins_then_the_callers_then_thirty(self):
        self.assertEqual(takes.resolve_seconds({"seconds": 45}, 20), 45); self.assertEqual(takes.resolve_seconds({}, 20), 20); self.assertEqual(takes.resolve_seconds({}, None), 30)
        self.assertEqual(takes.resolve_seconds({"seconds": "soon"}, None), 30); self.assertEqual(takes.resolve_seconds({"seconds": 0}, 12), 12)

    def test_a_request_longer_than_the_path_allows_is_reported_not_silently_cut(self):
        n = takes.max_seconds(CAPS); self.assertGreater(n, 40); self.assertLess(n, 70)
        self.assertIn("longest", takes.length_note(120, CAPS)); self.assertEqual(takes.length_note(30, CAPS), "")


class Overlap(unittest.TestCase):
    """An SVI clip begins by replaying the last 5 frames of the previous clip (measured: frames 1-5 of a clip match the previous clip's frames 77-81 at PSNR 35-38)."""
    def test_the_overlap_is_the_anchor_frame_plus_four_per_carried_latent_frame(self):
        self.assertEqual(takes.wan_svi.overlap_frames(1), 5); self.assertEqual(takes.wan_svi.overlap_frames(2), 9); self.assertEqual(takes.wan_svi.overlap_frames(0), 0)

    def test_the_chain_reports_the_overlap_only_for_svi(self):
        t = ChainMode(); self.assertEqual(t.run_chain("svi")[0].skip, 5); self.assertEqual(t.run_chain("frame")[0].skip, 0)


class Join(unittest.TestCase):
    """SVI clips overlap by 5 frames (wan_svi.overlap_frames). Cutting them left 3-6x jumps at the joins; fading across the overlap (xfade) measured 1.5-3.2x on real clips, cutting 2.2-3.7x, nothing 2.9-5.3x."""
    def test_one_fade_per_join_each_starting_where_the_previous_clip_still_has_the_overlap_left(self):
        g = takes.join_filter(4, frames=81, fps=16, skip=5)
        self.assertEqual(g.count("xfade="), 3); self.assertIn("duration=0.3125", g)
        offs = [float(x.split("offset=")[1].split("[")[0]) for x in g.split(";")]; self.assertEqual(offs, [4.75, 9.5, 14.25])          # (81-5)/16, then 76 more frames each
        self.assertTrue(g.endswith("[x3]")); self.assertTrue(g.startswith("[0:v][1:v]xfade"))

    def test_clip_durations_account_for_the_overlap_of_every_clip_after_the_first(self):
        self.assertEqual(takes.nominal_durs(3, 81, 16, 5), [81 / 16, 76 / 16, 76 / 16]); self.assertEqual(takes.nominal_durs(2, 81, 16, 0), [81 / 16, 81 / 16])

    def test_a_single_clip_needs_no_join(self): self.assertIsNone(takes.join_filter(1, 81, 16, 5))


class PictureRefs(unittest.TestCase):
    """The user's photos must reach the picture even when the planner does not name them (all couple videos so far were drawn without the owner's photos)."""
    def test_photos_the_planner_names_are_used_as_named_and_the_text_is_unchanged(self):
        nums, text = takes.picture_refs("Leo from reference image 2 walks", 3); self.assertEqual((nums, text), ([2], "Leo from reference image 2 walks"))

    def test_when_the_planner_names_none_the_first_two_photos_are_attached_and_the_picture_says_so(self):
        nums, text = takes.picture_refs("A couple strolling", 3)
        self.assertEqual(nums, [1, 2]); self.assertTrue(text.startswith("A couple strolling")); self.assertIn("reference image 1 and reference image 2", text)

    def test_one_photo_and_no_photo(self):
        nums, text = takes.picture_refs("A teacher", 1); self.assertEqual(nums, [1]); self.assertIn("reference image 1.", text); self.assertNotIn("and reference", text)
        self.assertEqual(takes.picture_refs("A teacher", 0), ([], "A teacher"))

    def test_the_added_sentence_keeps_a_full_length_picture_text_inside_the_500_character_cap(self):
        nums, text = takes.picture_refs("x" * 400, 3); self.assertLessEqual(len(text) + len(", no text in image"), 500)


class Pace(unittest.TestCase):
    """Default pace of the takes path (measured 2026-11-25, same picture/prompt, motion = mean frame-to-frame change: 1.0x 4.2, 1.25x 5.8, 1.5x 8.3, 2x 10.9): the newer lightx2v 1022 LoRAs with the high-noise LoRA at 1.25x, and a planner that asks for natural pace."""
    def test_the_takes_section_sets_the_loras_and_the_high_noise_strength_for_the_takes_path_only(self):
        c, _ = takes.wan_cfg(CFG, CAPS); t = CFG["takes"]
        self.assertEqual(c["wan"]["lora_hi"], t["lora_hi"]); self.assertEqual(c["wan"]["lora_lo"], t["lora_lo"]); self.assertEqual(c["wan"]["lora_hi_strength"], 1.25)
        self.assertIn("1022", t["lora_hi"]); self.assertIn("1022", t["lora_lo"]); self.assertNotIn("1022", CFG["wan"]["lora_hi"]); self.assertNotIn("lora_hi_strength", CFG["wan"])       # the director path keeps v1 at strength 1

    def test_a_config_without_these_keys_leaves_the_director_values_alone(self):
        bare = copy.deepcopy(CFG); [bare["takes"].pop(k, None) for k in ("lora_hi", "lora_lo", "hi_lora_strength")]
        c, _ = takes.wan_cfg(bare, CAPS); self.assertEqual(c["wan"]["lora_hi"], CFG["wan"]["lora_hi"]); self.assertNotIn("lora_hi_strength", c["wan"])

    def test_the_high_noise_expert_gets_the_strength_and_the_low_noise_expert_stays_at_one(self):
        from img_video import wan
        w = copy.deepcopy(CFG["wan"]); w["lora_hi_strength"] = 1.25
        self.assertEqual(wan._loaders(w, "hi", 0, 0)["20"]["inputs"]["strength_model"], 1.25); self.assertEqual(wan._loaders(w, "lo", 0, 0)["20"]["inputs"]["strength_model"], 1.0)
        self.assertEqual(wan._loaders(CFG["wan"], "hi", 0, 0)["20"]["inputs"]["strength_model"], 1.0)                          # director path: unchanged

    def test_svi_graphs_carry_the_strength_too(self):
        from img_video import wan_svi
        w = copy.deepcopy(CFG["wan"]); w["lora_hi_strength"] = 1.25; g = wan_svi.hi_graph(w, {"prompt": "p", "image_name": "a.png", "seed": 1}, 832, 480, 81, 1, None)
        self.assertEqual(g["20"]["inputs"]["strength_model"], 1.25); self.assertEqual(g["21"]["inputs"]["strength_model"], 1.0)               # the SVI LoRA stays at 1

    def test_the_planner_is_told_to_describe_motion_at_natural_speed_and_the_continuation_says_so(self):
        low = takes.PLAN_ASK.lower()
        for w in ("natural", "real-time", "never use", "slowly", "gently", "smoothly"): self.assertIn(w, low)
        self.assertNotIn("smoothly", takes.CONTINUE.lower()); self.assertIn("natural pace", takes.CONTINUE.lower())
        self.assertNotIn("smoothly from the previous clip", low)


class Audio(unittest.TestCase):
    def test_each_line_starts_at_its_clip_and_a_line_never_overlaps_the_next(self):
        starts = takes.line_starts([5.0, 5.0, 5.0], [2.0, 6.5, 1.0], lead=0.4, tail=0.3)
        self.assertEqual(starts[0], 0.4); self.assertEqual(starts[1], 5.4); self.assertGreaterEqual(starts[2], starts[1] + 6.5 + 0.3 - 1e-9)

    def test_the_ffmpeg_graph_places_every_line_and_mixes_music_only_when_there_is_a_track(self):
        g = takes.audio_graph([0.4, 5.4]); self.assertIn("adelay=400|400", g); self.assertIn("adelay=5400|5400", g); self.assertIn("amix=inputs=2", g)


class Music(unittest.TestCase):
    def lib(self): return [{"id": "calm_ambient", "mood": "calm", "path": "/x/a.wav", "file": "a.wav"}, {"id": "rock_energetic", "mood": "rock energetic", "path": "/x/b.wav", "file": "b.wav"}]

    def test_the_mood_picks_a_track_and_no_match_still_gives_a_random_one(self):
        with mock.patch.object(takes.music, "load_library", return_value=self.lib()), mock.patch.object(takes.music, "choose", return_value=self.lib()[1]): self.assertEqual(takes.pick_music(CFG, "rock")["id"], "rock_energetic")
        with mock.patch.object(takes.music, "load_library", return_value=self.lib()), mock.patch.object(takes.music, "choose", return_value=None): self.assertIn(takes.pick_music(CFG, "unmatched mood")["id"], ("calm_ambient", "rock_energetic"))

    def test_no_library_or_no_music_wanted_means_no_music(self):
        with mock.patch.object(takes.music, "load_library", return_value=[]): self.assertIsNone(takes.pick_music(CFG, "rock"))
        self.assertIsNone(takes.pick_music(CFG, None))


class Cli(unittest.TestCase):
    def test_the_take_command_exists_and_the_run_command_is_unchanged(self):
        from img_video import cli
        p = cli.build_parser() if hasattr(cli, "build_parser") else None
        src = open(cli.__file__).read(); self.assertIn('"take"', src); self.assertIn("--reference", src); self.assertIn("cmd_run", src)

    def test_the_take_command_can_stop_after_the_first_pictures(self):
        from img_video import cli
        src = open(cli.__file__).read(); self.assertIn("--pictures-only", src); self.assertIn("pictures_only=a.pictures_only", src)
        import inspect; self.assertIn("pictures_only", inspect.signature(takes.run).parameters)

    def test_the_planner_temperature_comes_from_the_takes_section_and_is_low(self):
        self.assertIn("plan_temperature", open(takes.__file__).read()); self.assertLessEqual(float(CFG["takes"]["plan_temperature"]), 0.2)

    def test_a_failed_first_picture_is_redrawn_up_to_the_takes_retry_setting(self):
        src = open(takes.__file__).read(); self.assertIn("picture_retries", src); self.assertIn("picture_retries", open(__import__("pathlib").Path(takes.__file__).parent.parent / "config.toml").read())

    def test_the_take_command_reads_the_length_from_the_request_and_takes_facts_from_a_file(self):
        from img_video import cli
        src = open(cli.__file__).read(); self.assertIn("--research-file", src); i = src.index('tk.add_argument("query")'); self.assertIn("--seconds\", type=int, default=None", src[i:i + 900])

    def test_the_take_command_takes_a_chain_option_with_three_values(self):
        from img_video import cli
        src = open(cli.__file__).read(); self.assertIn("--chain", src); self.assertIn("choices=[\"auto\", \"svi\", \"frame\"]", src); self.assertIn("chain_arg=a.chain", src)


if __name__ == "__main__": unittest.main()
