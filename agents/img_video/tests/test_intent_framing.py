"""Two generic prompt changes, both stated in terms of any subject:
 - a photo's description of a subject keeps what it LOOKS like and drops its pose, the furniture and the place (a pose and a table in the description were drawn into every picture);
 - the analysis' rules also name what every picture must keep in view for the request's intent to land, which the camera and every shot then follow (no default camera, no topic named)."""
import unittest

from img_video import director

TOPIC_WORDS = ("dog", "leo", "harry", "hogwarts", "car", "race", "news", "studio", "weather", "table", "labrador", "paris")


class PhotoLook(unittest.TestCase):
    def test_both_photo_questions_say_to_leave_out_pose_furniture_and_place(self):
        for name, t in (("people only", director.PHOTO_ASK), ("with a request", director.PHOTO_ASK_REQUEST)):
            low = t.lower(); self.assertIn("pose", low, name); self.assertIn("furniture", low, name); self.assertIn("where", low, name)

    def test_the_wording_names_no_subject_or_place(self):
        for t in (director.PHOTO_ASK, director.PHOTO_ASK_REQUEST):
            low = t.lower().replace("a pair of shoes", "").replace("a car, a dog", "")                              # the existing examples of things a request can be about
            for w in ("harry", "hogwarts", "leo", "labrador", "table", "paris"): self.assertNotIn(w, low)

    def test_the_answer_format_is_unchanged(self):
        self.assertIn('"subjects"', director.PHOTO_ASK); self.assertIn('"at"', director.PHOTO_ASK); self.assertIn("at most 10 words", director.PHOTO_ASK); self.assertIn('"kind"', director.PHOTO_ASK_REQUEST)


class RulesAskForWhatMustStayInView(unittest.TestCase):
    def prompt(self):
        import tempfile
        from unittest import mock
        from img_video import llm
        from img_video.jobs import Job
        from test_director_cast import CAPS, CFG, ONE, make_fake
        seen = []
        fake = make_fake(ONE, [["harry"], ["harry"]])
        def spy(c, system, user, *a, **k):
            if "before anything is drawn. First" in system: seen.append(user)
            return fake(c, system, user, *a, **k)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(llm, "ask_json", spy):
            job = Job.create(d, {"query": "q", "count": 2, "aspect": "16:9", "video": True})
            job.write("plan.json", {"count": 2, "needs_web": False, "research_questions": [], "tone": "t", "narrated": True}); job.write("research.json", [])
            director.direct(job, CFG, CAPS)
        return seen[0]

    def test_the_rules_ask_for_what_every_picture_must_keep_in_view(self):
        t = self.prompt(); i = t.index('"rules"'); part = t[i:i + 700].lower()
        self.assertIn("keep in view", part); self.assertIn("intent", part)

    def test_it_names_no_topic_and_no_camera(self):
        t = self.prompt(); i = t.index('"rules"'); part = t[i:i + 700].lower()
        for w in TOPIC_WORDS: self.assertNotIn(w, part)
        for w in ("eye-level", "eye level", "low-angle", "tracking"): self.assertNotIn(w, part)

    def test_the_rules_reach_the_style_and_every_shot(self):
        import inspect
        self.assertIn("Rules every picture must obey", inspect.getsource(director.decide)); self.assertIn("Rules every picture must obey", inspect.getsource(director.shots))


if __name__ == "__main__": unittest.main()
