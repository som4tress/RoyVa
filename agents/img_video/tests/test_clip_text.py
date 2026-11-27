"""[director] take_quality: each clip's text carries its picture's look line, so moving hands and clothes keep their details."""
import copy
import unittest

from img_video import config, video

CFG = config.load()[0]
CFG["director"] = dict(CFG["director"], chain="off")      # these tests start from the baseline (chain off); the live config chains since 2026-11-26


class ClipText(unittest.TestCase):
    S = {"motion": "They walk left to right.", "cast_line": "Wife (right in reference image 1): red dress, black leather gloves."}

    def test_the_look_line_follows_the_motion_without_reference_words(self):
        self.assertEqual(video.clip_text(CFG, self.S), "They walk left to right. Wife: red dress, black leather gloves.")

    def test_no_cast_or_old_director_keeps_the_motion_only(self):
        self.assertEqual(video.clip_text(CFG, {"motion": "Waves roll."}), "Waves roll.")
        old = copy.deepcopy(CFG); old["director"]["take_quality"] = False
        self.assertEqual(video.clip_text(old, self.S), "They walk left to right.")


if __name__ == "__main__": unittest.main()
