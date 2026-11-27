"""Fixed set: when a whole piece happens in ONE unchanging place seen from a camera that does not travel (a studio, a desk, a classroom), the place is drawn ONCE, empty, before any shot,
and every picture gets it as a reference so the room is the same in all of them. It rides the same path as the portraits (numbered after the user's photos and the portraits, drawn first, uploaded once).
A piece that moves between places has no set and must come out exactly as before (pinned by test_baseline_single_voice and test_portraits)."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from img_video import director, llm
from img_video.jobs import Job
from test_director_cast import CAPS, CFG, ONE, TWO, make_fake
from test_portraits import cfg_with, direct, neutral_scenes
from test_reference_photo import photo

SET = "A modern television newsroom: a curved desk, a wall of large blank screens, soft blue light"


def with_set(fake, value=SET):
    """The shared fake writer, with a "set" in its analysis."""
    def wrapped(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        if "before anything is drawn. First" in system:
            seen = fake(c, system, user, temperature, max_tokens, None, attempts); seen["set"] = value
            err = check(seen) if check else None; assert err is None, err; return seen
        return fake(c, system, user, temperature, max_tokens, check, attempts)
    return wrapped


def run(characters, shot_chars, value=SET, cfg=None, photos=None):
    return direct(characters, shot_chars, cfg=cfg, photos=photos, llm_fn=with_set(neutral_scenes(make_fake(characters, shot_chars)), value))


def plain(characters, shot_chars): return direct(characters, shot_chars, llm_fn=neutral_scenes(make_fake(characters, shot_chars)))


class Normalize(unittest.TestCase):
    def an(self, **kw): return director._norm_cast({"shot_list": [{"characters": []}, {"characters": []}], **kw}, 2)

    def test_a_description_is_kept_cleaned(self):
        self.assertEqual(self.an(**{"set": "  A studio\n with a desk "})["set"], "A studio with a desk")

    def test_anything_that_is_not_text_is_no_set(self):
        for bad in (None, 7, ["a"], {"a": 1}, "", "   "): self.assertEqual(self.an(**{"set": bad})["set"], "", bad)
        self.assertEqual(self.an()["set"], "")

    def test_a_long_description_is_cut(self): self.assertLessEqual(len(self.an(**{"set": "x " * 400})["set"]), 300)


class SetMaster(unittest.TestCase):
    def test_a_fixed_place_is_drawn_once_before_the_shots_and_every_picture_carries_it(self):
        dr, it, msgs = run(ONE, [["harry"], ["harry"], ["harry"]])
        spec = msgs[0][1]; self.assertEqual(msgs[0][0], "portraits"); s = [x for x in spec if x.get("set")]
        self.assertEqual(len(s), 1); self.assertEqual(s[0]["number"], max(x["number"] for x in spec))            # numbered after the portraits: the user's photos and the portraits keep their numbers
        self.assertIn(SET, s[0]["prompt"]); self.assertIn("no people", s[0]["prompt"].lower()); self.assertTrue(it["portraits"] == spec)
        for x in it["items"]: self.assertEqual(x["refs"], [1, s[0]["number"]])                                    # the person's portrait first, the room last
        self.assertIn("reference image 2", it["items"][0]["image_prompt"].lower()); self.assertIn("Harry (reference image 1)", it["items"][0]["image_prompt"])

    def test_the_room_is_drawn_empty_with_blank_screens_in_the_videos_look(self):
        _, it, _ = run(ONE, [["harry"], ["harry"]]); p = [x for x in it["portraits"] if x.get("set")][0]["prompt"]
        self.assertIn("anime", p); self.assertIn("sharp", p); self.assertLessEqual(len(p), CFG["limits"]["image_prompt_chars"]); self.assertNotIn("sheet", p)
        self.assertNotIn("sheet", [k for x in it["portraits"] if x.get("set") for k in x])

    def test_the_set_is_not_a_cast_member_and_not_in_the_cast_list(self):
        dr, it, _ = run(ONE, [["harry"], ["harry"]]); self.assertEqual([c["id"] for c in dr["cast"]], ["harry"]); self.assertEqual([c["id"] for c in it["cast"]], ["harry"])

    def test_no_set_gives_exactly_the_old_output(self):
        a = plain(ONE, [["harry"], ["harry"], ["harry"]]); b = run(ONE, [["harry"], ["harry"], ["harry"]], value="")
        self.assertEqual(a[1], b[1]); self.assertEqual(a[2], b[2]); self.assertFalse(any(x.get("set") for x in b[1].get("portraits", [])))

    def test_switched_off_gives_exactly_the_old_output(self):
        a = plain(ONE, [["harry"], ["harry"]]); b = run(ONE, [["harry"], ["harry"]], cfg=cfg_with(fixed_set=False))
        self.assertEqual(a[1], b[1])

    def test_one_picture_has_no_set(self):
        _, it, msgs = run(ONE, [["harry"]]); self.assertFalse(any(x.get("set") for x in it.get("portraits", [])))

    def test_a_set_with_nobody_in_it(self):
        _, it, _ = run([], [[], [], []]); s = [x for x in it["portraits"] if x.get("set")]
        self.assertEqual(len(s), 1); self.assertEqual(s[0]["number"], 1)
        self.assertTrue(all(x["refs"] == [1] for x in it["items"])); self.assertIn("reference image 1", it["items"][0]["image_prompt"].lower())
        self.assertLessEqual(len(it["items"][0]["image_prompt"]), CFG["limits"]["image_prompt_chars"])

    def test_numbers_follow_the_users_photos_and_the_portraits(self):
        _, it, msgs = run(TWO, [["harry"], ["harry", "ginny"], ["ginny"]], cfg=cfg_with(portrait_layout="separate"))
        nums = [x["number"] for x in msgs[0][1]]; self.assertEqual(nums, [1, 2, 3]); self.assertTrue(msgs[0][1][-1].get("set"))

    def test_three_references_would_be_too_many_so_the_room_is_left_out_of_that_picture(self):
        _, it, _ = run(TWO, [["harry", "ginny"], ["harry"], ["ginny"]], cfg=cfg_with(portrait_layout="separate"))
        self.assertEqual(it["items"][0]["refs"], [1, 2])                                                         # both people: two references already (the measured cap), no room reference
        self.assertEqual(it["items"][1]["refs"], [1, 3]); self.assertEqual(it["items"][2]["refs"], [2, 3])

    def test_the_prompt_stays_within_the_cap(self):
        _, it, _ = run(TWO, [["harry"], ["harry", "ginny"], ["ginny"]])
        for x in it["items"]: self.assertLessEqual(len(x["image_prompt"]), CFG["limits"]["image_prompt_chars"])


class ShotWriter(unittest.TestCase):
    def test_the_shot_writer_is_told_the_place_is_fixed_only_when_there_is_a_set(self):
        seen = []
        def spy(fake):
            def w(c, system, user, *a, **k): seen.append((system, user)); return fake(c, system, user, *a, **k)
            return w
        direct(ONE, [["harry"], ["harry"]], llm_fn=spy(with_set(neutral_scenes(make_fake(ONE, [["harry"], ["harry"]]))))); s = [u for sy, u in seen if "ONE shot" in sy]
        self.assertTrue(s and all("fixed place" in u for u in s)); seen.clear()
        direct(ONE, [["harry"], ["harry"]], llm_fn=spy(with_set(neutral_scenes(make_fake(ONE, [["harry"], ["harry"]])), ""))); s = [u for sy, u in seen if "ONE shot" in sy]
        self.assertTrue(s and not any("fixed place" in u for u in s))

    def test_the_analysis_asks_for_a_set_in_neutral_words(self):
        t = director.SET_CLAUSE.lower(); self.assertIn("one unchanging place", t); self.assertIn("empty string", t)
        for w in ("news", "studio anchor", "headline"): self.assertNotIn(w, t)


class Stage(unittest.TestCase):
    def test_the_room_is_drawn_after_the_portraits_at_the_pictures_size_and_sent_last(self):
        from test_portraits import PictureStage
        run_images = PictureStage.run_images.__get__(PictureStage())
        port = [{"number": 1, "id": "m", "name": "Maya", "prompt": "Maya: tall, red coat. Plain studio background"}, {"number": 2, "id": "set", "name": "the set", "set": True, "prompt": "A studio. No people"}]
        items = [{"topic": "a", "caption": "c", "image_prompt": "s1", "refs": [1, 2]}, {"topic": "b", "caption": "c", "image_prompt": "s2", "refs": [2]}]
        calls, uploads, files, err = run_images(items, port); self.assertIsNone(err)
        self.assertTrue(calls[0][0].startswith("Maya")); self.assertTrue(calls[1][0].startswith("A studio")); self.assertEqual((calls[0][1], calls[1][1]), ({}, {}))      # both drawn plain, first
        self.assertEqual(sorted(files), ["1.png", "2.png"]); self.assertEqual([u[1] for u in uploads], [files["1.png"], files["2.png"]])                          # uploaded in number order
        self.assertEqual([c[1].get("refs") for c in calls[2:]], [[uploads[0][0], uploads[1][0]], [uploads[1][0]]])


    def test_a_chained_shot_gets_the_previous_final_picture_as_its_last_reference(self):
        from test_portraits import PictureStage
        run_images = PictureStage.run_images.__get__(PictureStage())
        port = [{"number": 1, "id": "m", "name": "Maya", "prompt": "Maya: tall, red coat. Plain studio background"}]
        items = [{"topic": "a", "caption": "c", "image_prompt": "s1", "refs": [1]}, {"topic": "b", "caption": "c", "image_prompt": "s2", "prev": True}]
        calls, uploads, files, err = run_images(items, port); self.assertIsNone(err)
        prev = [u for u in uploads if u[0].startswith("prev_")]; self.assertEqual(len(prev), 1); self.assertEqual(prev[0][1], calls[1][0] and b"PNG-2")      # the first shot's picture (2nd generate call)
        self.assertEqual(calls[2][1].get("refs"), [prev[0][0]])

if __name__ == "__main__": unittest.main()
