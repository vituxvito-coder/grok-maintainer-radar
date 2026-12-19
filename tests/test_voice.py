import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from grok_issue_triage.cli import load_voice_file, main
from grok_issue_triage.github_api import fetch_maintainer_comments
from grok_issue_triage.radar import suggested_reply
from grok_issue_triage.voice import (
    apply_voice,
    describe_voice,
    draft_reply,
    grok_draft_reply,
    learn_voice,
    select_voice_samples,
)

HEY_COMMENTS = [
    "Hey — thanks for the report. Which version are you on, and does it "
    "still happen with a fresh config? That'll tell us where to look.\n\n"
    "Cheers, Sam",
    "Hey, good catch. I can't reproduce it on macOS, so could you share "
    "the exact steps? A tiny repro repo would be perfect.\n\nCheers, Sam",
    "Hey — this one's a duplicate of the startup thread, so I'll close "
    "it here and keep everything in one place.\n\nCheers, Sam",
    "Hey, thanks for suggesting this. What are you trying to do today "
    "that it'd unblock? That helps me judge the queue.\n\nCheers, Sam",
]

FORMAL_COMMENTS = [
    "Thank you for the detailed report. I am looking into this and I "
    "will update the issue when I have a fix ready for testing.",
    "Thank you for the suggestion. I do not have a timeline for this "
    "yet, but I will keep the issue open so it is not lost.",
    "Thank you for asking. I am adding the answer here so that other "
    "people who search for this can find it in one place.",
]


class LearnVoiceTest(unittest.TestCase):
    def test_learns_greeting_signoff_and_habits(self):
        profile = learn_voice(HEY_COMMENTS)
        self.assertTrue(profile["usable"])
        self.assertEqual(profile["greeting"], "hey")
        self.assertEqual(profile["greeting_share"], 1.0)
        self.assertEqual(profile["signoff"], "Cheers, Sam")
        self.assertEqual(profile["emoji_rate"], 0.0)
        self.assertEqual(profile["exclamation_rate"], 0.0)
        self.assertGreaterEqual(profile["question_rate"], 0.5)
        self.assertIn("Cheers, Sam", describe_voice(profile))

    def test_bots_and_one_liners_carry_no_voice(self):
        comments = [
            {"body": "Hey there, this is a long enough comment to count "
                     "as a voice sample for the profile.",
             "user": {"login": "dependabot[bot]", "type": "Bot"}},
            {"body": "+1", "user": {"login": "sam", "type": "User"}},
            "fixed",
        ]
        profile = learn_voice(comments)
        self.assertEqual(profile["sample_count"], 0)
        self.assertFalse(profile["usable"])

    def test_too_few_samples_is_reported_not_guessed(self):
        profile = learn_voice(HEY_COMMENTS[:2])
        self.assertFalse(profile["usable"])
        self.assertIn("only 2", describe_voice(profile))
        reply = "Thanks for the report. Could you share a repro?"
        self.assertEqual(apply_voice(reply, profile), reply)

    def test_quotes_and_code_are_not_voice(self):
        comments = [
            "> someone else said this at length in a quoted block here\n"
            "```\nTraceback (most recent call last): boom\n```\n"
            "Hey — thanks, I can reproduce this one now. Which version "
            "are you on?\n\nCheers, Sam",
        ] + HEY_COMMENTS[1:]
        samples = select_voice_samples(comments, limit=5)
        self.assertFalse(any("Traceback" in s for s in samples))
        self.assertFalse(any("someone else" in s for s in samples))


class SelectSamplesTest(unittest.TestCase):
    def test_dedupes_canned_replies_and_caps_limit(self):
        canned = ("Hey — thanks for the report, could you share your "
                  "version and the steps to reproduce it please?")
        comments = [canned] * 6 + HEY_COMMENTS
        samples = select_voice_samples(comments, limit=3)
        self.assertLessEqual(len(samples), 3)
        self.assertEqual(len(set(samples)), len(samples))
        self.assertLessEqual(
            sum(canned[:40] in s for s in samples), 1)


class ApplyVoiceTest(unittest.TestCase):
    def test_template_reply_takes_on_the_voice(self):
        profile = learn_voice(HEY_COMMENTS)
        reply = suggested_reply(
            {"category": "bug", "priority": "P1", "duplicate_of": None},
            voice=profile)
        self.assertTrue(reply.startswith("Hey — thanks"))
        self.assertTrue(reply.rstrip().endswith("Cheers, Sam"))

    def test_duplicate_reply_keeps_canonical_ref_in_voice(self):
        profile = learn_voice(HEY_COMMENTS)
        reply = suggested_reply(
            {"category": "bug", "priority": "P1", "duplicate_of": 42},
            voice=profile)
        self.assertIn("#42", reply)
        self.assertTrue(reply.startswith("Hey —"))
        self.assertTrue(reply.rstrip().endswith("Cheers, Sam"))

    def test_formal_voice_expands_contractions(self):
        profile = learn_voice(FORMAL_COMMENTS)
        reply = apply_voice(
            "Thanks — sorry you're hitting this, we'll look at it!",
            profile)
        self.assertIn("you are", reply)
        self.assertIn("we will", reply)
        self.assertNotIn("!", reply)  # formal samples never use it

    def test_terse_voice_trims_but_never_drops_issue_ref(self):
        terse = [
            "Hey, thanks. Which version is this on?\n\n— Sam",
            "Hey, good catch. Can you share a repro?\n\n— Sam",
            "Hey, thanks. What OS are you seeing this on?\n\n— Sam",
        ]
        profile = learn_voice(terse)
        self.assertEqual(profile["length"], "terse")
        reply = apply_voice(
            "Thanks for reporting this today. This is the same issue "
            "as the earlier thread. Please follow #42 for updates. "
            "We will keep the discussion in one place from now on.",
            profile)
        self.assertIn("#42", reply)
        self.assertLess(len(reply.split()), 40)


class GrokDraftTest(unittest.TestCase):
    RESULT = {"number": 7, "title": "Crash on startup", "category": "bug",
              "priority": "P0", "duplicate_of": 3,
              "summary": "Crash on startup."}
    ISSUE = {"number": 7, "title": "Crash on startup",
             "body": "Black window then it closes."}

    def _mock(self, content):
        payload = json.dumps(
            {"choices": [{"message": {"content": content}}]}).encode()
        return io.BytesIO(payload)

    def test_grok_drafts_from_samples(self):
        profile = learn_voice(HEY_COMMENTS)
        samples = select_voice_samples(HEY_COMMENTS)
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["payload"] = json.loads(req.data.decode())
            return self._mock(
                "Hey — thanks, this is the same crash as #3, so I'll "
                "close this one and keep it in one place.\n\nCheers, Sam")

        with patch("grok_issue_triage.voice.urllib.request.urlopen",
                   side_effect=fake_urlopen):
            text = grok_draft_reply(self.RESULT, self.ISSUE, samples,
                                    profile, api_key="test")
        self.assertIn("#3", text)
        prompt = captured["payload"]["messages"][1]["content"]
        self.assertIn("Cheers, Sam", prompt)      # style examples sent
        self.assertIn("Duplicate of: #3", prompt)

    def test_draft_losing_duplicate_ref_falls_back(self):
        profile = learn_voice(HEY_COMMENTS)
        samples = select_voice_samples(HEY_COMMENTS)

        def fake_urlopen(req, timeout=None):
            return self._mock("Hey — thanks, closing this as a "
                              "duplicate.\n\nCheers, Sam")  # no #3

        with patch("grok_issue_triage.voice.urllib.request.urlopen",
                   side_effect=fake_urlopen):
            reply, source = draft_reply(
                self.RESULT, self.ISSUE, profile, samples,
                use_grok=True, api_key="test")
        self.assertEqual(source, "template-voice")
        self.assertIn("#3", reply)

    def test_offline_source_is_named(self):
        profile = learn_voice(HEY_COMMENTS)
        _reply, source = draft_reply(
            {**self.RESULT, "duplicate_of": None}, self.ISSUE, profile,
            [], use_grok=False)
        self.assertEqual(source, "template-voice")


class FetchCommentsTest(unittest.TestCase):
    def test_only_the_maintainers_comments(self):
        page = [
            {"body": "mine", "user": {"login": "Sam", "type": "User"}},
            {"body": "theirs", "user": {"login": "other", "type": "User"}},
            {"body": "bot", "user": {"login": "sam", "type": "Bot"}},
        ]
        with patch("grok_issue_triage.github_api._request",
                   return_value=page) as request:
            found = fetch_maintainer_comments("sam/project")
        self.assertEqual([c["body"] for c in found], ["mine"])
        self.assertIn("issues/comments", request.call_args[0][0])


class CliVoiceTest(unittest.TestCase):
    def test_demo_voice_replies(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["--demo", "--replies", "--voice"])
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("Suggested first replies (in your voice)", text)
        self.assertIn("learned from 5 maintainer comments", text)
        self.assertIn("Cheers, Sam", text)
        self.assertIn("#101", text)  # duplicate draft keeps its ref

    def test_demo_json_carries_voice_profile(self):
        out = io.StringIO()
        with redirect_stdout(out):
            main(["--demo", "--voice", "--json"])
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["voice"]["greeting"], "hey")
        self.assertTrue(all(r["reply_source"] == "template-voice"
                            for r in payload["issues"]))

    def test_voice_file_formats(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            json_file = Path(tmp) / "v.json"
            json_file.write_text(json.dumps(HEY_COMMENTS))
            self.assertEqual(load_voice_file(str(json_file)),
                             HEY_COMMENTS)
            text_file = Path(tmp) / "v.txt"
            text_file.write_text("\n---\n".join(HEY_COMMENTS))
            self.assertEqual(len(load_voice_file(str(text_file))), 4)


if __name__ == "__main__":
    unittest.main()
