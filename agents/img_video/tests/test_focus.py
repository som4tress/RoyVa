"""Two things the director's big analysis misses on some requests are asked again, once, in a short focused call (a failed or empty answer changes nothing):
 - a fixed set: the request puts its speakers or subject in one unchanging place (a studio, a room, a stage);
 - narrators: someone shown on screen speaks (a presenter, host, reporter, teacher), or the request names a speaker's gender; their voice must match the person drawn.
And no two lines of a narration may repeat each other (asked once per shot)."""
import tempfile
import unittest
from unittest import mock

from img_video import director, llm, voices
from img_video.jobs import Job
from test_director_cast import CAPS, CFG, ONE, make_fake
from test_portraits import cfg_with, direct, neutral_scenes

ROOM = "A modern studio with a wide screen wall and a desk"
WHO = [{"id": "host", "label": "the presenter", "gender": "female", "character": "harry"}]


def run(focus, characters=ONE, shots=(["harry"], ["harry"], ["harry"]), main=None, cfg=None, video=True, narrated=True):
    """direct() with the shared fake writer; a call whose system text starts 'You check' is answered by `focus` (a dict, an exception, or a function of the user text). Returns (direction, items, prompts of the focused calls, all other user prompts)."""
    fake = neutral_scenes(make_fake(characters, [list(s) for s in shots])); asked, other = [], []
    def wrapped(c, system, user, temperature=0.6, max_tokens=4000, check=None, attempts=3):
        if system.startswith("You check"):
            asked.append(user)
            if isinstance(focus, Exception): raise focus
            o = focus(user) if callable(focus) else dict(focus)
            err = check(o) if check else None
            if err: raise llm.LLMError(err)
            return o
        other.append(user)
        o = fake(c, system, user, temperature, max_tokens, check, attempts)
        if "before anything is drawn. First" in system and main: o.update(main)
        return o
    dr, it, msgs = direct(characters, [list(s) for s in shots], cfg=cfg, llm_fn=wrapped); return dr, it, asked, other


class FixedSet(unittest.TestCase):
    def test_a_set_the_big_analysis_missed_is_adopted(self):
        dr, it, asked, _ = run({"set": ROOM}); self.assertEqual(len(asked), 1)
        self.assertTrue(any(x.get("set") for x in it["portraits"])); self.assertIn(ROOM, [x for x in it["portraits"] if x.get("set")][0]["prompt"])

    def test_a_set_the_analysis_found_is_not_asked_again(self):
        _, it, asked, _ = run({"set": "other"}, main={"set": ROOM})
        self.assertIn(ROOM, [x for x in it["portraits"] if x.get("set")][0]["prompt"])                            # the analysis's own answer is kept; the call is still made for the voice and asks both

    def test_no_is_no(self):
        _, it, asked, _ = run({"set": ""}); self.assertEqual(len(asked), 1); self.assertFalse(any(x.get("set") for x in it.get("portraits", [])))

    def test_not_asked_when_switched_off_or_one_picture(self):
        _, _, a1, _ = run({"set": ROOM}, cfg=cfg_with(fixed_set=False)); self.assertFalse([a for a in a1 if '"set"' in a])
        _, _, a2, _ = run({"set": ROOM}, shots=(["harry"],)); self.assertFalse([a for a in a2 if '"set"' in a])

    def test_a_failed_call_changes_nothing(self):
        a = run({"set": ""})[1]; b = run(llm.LLMError("boom"))[1]; self.assertEqual(a, b)

    def test_the_question_names_no_topic(self):
        _, _, asked, _ = run({"set": ""}); t = asked[0].lower()
        for w in ("news", "weather", "milpitas", "forecaster", "hogwarts", "paris"): self.assertNotIn(w, t)
        self.assertIn("one unchanging place", t)


class Narrators(unittest.TestCase):
    def test_an_on_screen_speaker_the_analysis_missed_gets_a_voice(self):
        dr, it, asked, _ = run({"set": "", "narrators": WHO})
        self.assertEqual([(x["id"], x["gender"]) for x in dr["narrators"]], [("host", "female")]); self.assertEqual(dr["narrators"][0]["character"], "harry")

    def test_the_speakers_gender_reaches_the_cast_writer(self):
        _, _, _, other = run({"set": "", "narrators": WHO}); t = [u for u in other if "fixing every open detail" in u or "Characters:" in u]
        self.assertTrue(any("female" in u and "harry" in u.lower() for u in t))

    def test_no_speaker_keeps_the_default_voice(self):
        dr, _, asked, _ = run({"set": "", "narrators": []}); self.assertNotIn("narrators", dr)

    def test_narrators_are_not_asked_for_when_the_analysis_has_them(self):
        main = {"narrators": [{"id": "a", "label": "A", "gender": "male"}]}; _, _, asked, _ = run({"set": "", "narrators": WHO}, main=main)
        self.assertFalse([a for a in asked if '"narrators"' in a])

    def test_a_narrated_video_is_asked_about_voices_and_a_silent_one_is_not(self):
        calls = []
        def f(user): calls.append(user); return {"set": ""}
        run(f); self.assertTrue(any('"narrators"' in c for c in calls))                                          # narrated: asked
        from test_director_cast import CFG as C
        silent = []
        fake = neutral_scenes(make_fake(ONE, [["harry"], ["harry"]]))
        def w(c, system, user, *a, **k):
            if system.startswith("You check"): silent.append(user); return {"set": ""}
            return fake(c, system, user, *a, **k)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", w):
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True}); job.write("plan.json", {"count": 2, "needs_web": False, "research_questions": [], "tone": "t", "narrated": False}); job.write("research.json", [])
            director.direct(job, cfg_with(), CAPS)
        self.assertFalse(any('"narrators"' in c for c in silent))

    def test_the_question_names_no_topic_and_is_about_who_speaks(self):
        t = director.NARRATORS_FOCUS.lower()                                                                       # the wording itself (the characters list in the prompt is data)
        for w in ("news", "weather", "milpitas", "forecaster", "hogwarts", "paris", "harry"): self.assertNotIn(w, t)
        self.assertIn("presenter", t); self.assertIn("first person", t)

    def test_a_bad_gender_is_dropped_by_the_existing_cleaning(self):
        dr, *_ = run({"set": "", "narrators": [{"id": "x", "label": "x", "gender": "robot"}]}); self.assertNotIn("narrators", dr)


class NoRepeats(unittest.TestCase):
    def shot(self, line, **kw): return {"scene": {"subject": "s", "setting": "p", "colors": "c"}, "caption": "c", "motion": "m", "narration": line, **kw}

    def test_a_line_that_repeats_an_earlier_one_is_asked_to_change_once(self):
        chk = director._shot_check(200, None, True, True, None, False, None, ["San Jose sees highs of 72 degrees with clear skies."])
        self.assertIn("repeats", chk(self.shot("San Jose sees highs of 72 degrees with clear skies.")))
        self.assertIsNone(chk(self.shot("San Jose sees highs of 72 degrees with clear skies.")))                  # asked once, then it stands

    def test_a_near_duplicate_counts(self):
        chk = director._shot_check(200, None, True, True, None, False, None, ["Here is your current weather update for Northern California."])
        self.assertIsNotNone(chk(self.shot("Here is your Northern California weather update.")))

    def test_different_lines_and_the_first_line_pass(self):
        chk = director._shot_check(200, None, True, True, None, False, None, ["San Jose sees highs of 72 degrees."]); self.assertIsNone(chk(self.shot("Cupertino will be cooler with fog in the morning.")))
        self.assertIsNone(director._shot_check(200, None, True, True)(self.shot("Anything at all.")))

    def test_a_line_that_shares_only_the_subject_words_passes(self):
        chk = director._shot_check(200, None, True, True, None, False, None, ["Tesla recalls 100,000 cars over a brake fault."]); self.assertIsNone(chk(self.shot("Tesla shares fell four percent after the recall news.")))


if __name__ == "__main__": unittest.main()
