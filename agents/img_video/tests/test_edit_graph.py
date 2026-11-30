import unittest

from img_video import comfy, config, filmset

CFG, CAPS = config.load()
E = CFG["edit"]


def enc_of(g): return [n for n in g.values() if n["class_type"].startswith("TextEncodeQwenImageEdit")]


class EditGraphTests(unittest.TestCase):
    def test_up_to_three_pictures_use_the_stock_node_exactly_as_before(self):
        for k in (0, 1, 2, 3):
            g = comfy.edit_workflow("p", [f"a{i}.png" for i in range(k)], 1, 1328, 744, E)
            self.assertEqual({n["class_type"] for n in enc_of(g)}, {"TextEncodeQwenImageEditPlus"})

    def test_more_than_three_pictures_are_refused_not_sent_to_a_node_that_cannot_take_them(self):
        with self.assertRaises(comfy.ComfyError): comfy.edit_workflow("p", [f"a{i}.png" for i in range(4)], 1, 1328, 744, E)

    def test_at_cfg_1_one_encoder_feeds_both_sockets_and_the_empty_prompt_encoder_is_gone(self):
        for k in (1, 2, 3):
            g = comfy.edit_workflow("p", [f"a{i}.png" for i in range(k)], 1, 1328, 744, dict(E, cfg=1.0))
            self.assertEqual(len(enc_of(g)), 1); self.assertNotIn("4n", g)
            ks = g["6"]["inputs"]; self.assertEqual(ks["positive"], ["4", 0]); self.assertEqual(ks["negative"], ["4", 0])
            self.assertEqual(sorted(x for x in g["4"]["inputs"] if x.startswith("image")), [f"image{i}" for i in range(1, k + 1)])

    def test_above_cfg_1_the_separate_empty_prompt_encoder_over_the_same_pictures_is_kept(self):
        for k in (2, 3):
            g = comfy.edit_workflow("p", [f"a{i}.png" for i in range(k)], 1, 1328, 744, dict(E, cfg=2.5))
            self.assertEqual(len(enc_of(g)), 2); self.assertEqual(g["4n"]["inputs"]["prompt"], "")
            ks = g["6"]["inputs"]; self.assertEqual(ks["positive"], ["4", 0]); self.assertEqual(ks["negative"], ["4n", 0])
            self.assertEqual(sorted(x for x in g["4n"]["inputs"] if x.startswith("image")), sorted(x for x in g["4"]["inputs"] if x.startswith("image")))

    def test_the_subjects_per_shot_limit_is_the_stock_nodes_two_and_shot_spec_cuts_to_it(self):
        self.assertEqual(filmset.max_in_shot({}), 2); self.assertEqual(filmset.max_in_shot(CFG), 2)
        self.assertEqual(filmset.shot_spec({"place": "p", "framing": "wide"}, ["a", "b", "c", "d"], "x")["who"], ["a", "b"])


if __name__ == "__main__": unittest.main()
