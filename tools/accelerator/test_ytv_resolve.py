"""The resolver's refusal rules, with yt-dlp and the alert command faked.

Run from this folder: python3 -m unittest test_ytv_resolve
These rules decide how often the house asks YouTube anything, so a slip here is a bot flag.
"""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ytv_resolve as r  # noqa: E402

FUTURE = 4102444800  # 2100, so the fake urls never look expired
GOOD = json.dumps({"language": "de", "formats": [
    {"vcodec": "avc1", "acodec": "none", "protocol": "https", "height": 720,
     "url": "https://v/?expire=%d" % FUTURE},
    {"vcodec": "none", "acodec": "mp4a", "protocol": "https", "abr": 128,
     "url": "https://a/?expire=%d" % FUTURE},
]})
BOT = "ERROR: [youtube] x: Sign in to confirm you\u2019re not a bot."
PRIVATE = "ERROR: [youtube] x: Private video."


def reply(returncode=0, stdout="", stderr=""):
    return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class RefusalRules(unittest.TestCase):

    def setUp(self):
        r._blocked = False
        r._announced = None
        r._languages_dirty = False
        r._languages_loaded = True
        r._failed.clear()
        r._cache.clear()
        r._languages.clear()
        r._extractor.update(ok=None, checked_at=0, detail="not checked yet", version="?")
        self.replies = []
        self.asked = []
        self.alerts = []

        def run(command, **_):
            if command[0] != "yt-dlp" or "--version" in command:
                return reply(stdout="test")
            self.asked.append(command[1])
            return self.replies.pop(0)

        for patch in (mock.patch.object(r.subprocess, "run", run),
                      mock.patch.object(r, "_notify", self.alerts.append),
                      mock.patch.object(r, "print", lambda *a, **k: None, create=True)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_refusal_between_checks_is_announced_and_so_is_the_recovery(self):
        self.replies = [reply(stdout=GOOD), reply(1, stderr=BOT), reply(stdout=GOOD)]
        r._check_extractor()
        self.assertEqual(self.alerts, [])  # healthy at start is not news

        self.assertIsNone(r._resolve("aaaaaaaaaaa")[0])
        self.assertFalse(r.health()["ok"])
        self.assertEqual(len(self.alerts), 1)

        # Blocked: an ordinary lookup does not reach YouTube at all.
        asked = len(self.asked)
        self.assertIsNone(r._resolve("bbbbbbbbbbb")[0])
        self.assertEqual(len(self.asked), asked)
        self.assertEqual(len(self.alerts), 1)

        r._check_extractor()
        self.assertTrue(r.health()["ok"])
        self.assertEqual(len(self.alerts), 2)
        self.assertIn("again", self.alerts[1])

    def test_a_blocked_first_check_is_announced_once(self):
        self.replies = [reply(1, stderr=BOT), reply(1, stderr=BOT)]
        r._check_extractor()
        r._check_extractor()
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual(r.health()["extractor"]["ok"], False)

    def test_a_dead_clip_is_not_asked_about_twice(self):
        self.replies = [reply(1, stderr=PRIVATE)]
        self.assertIsNone(r._resolve("ccccccccccc")[0])
        self.assertIsNone(r._resolve("ccccccccccc")[0])
        self.assertEqual(len(self.asked), 1)
        self.assertFalse(r._blocked)

    def test_a_learned_language_is_marked_for_saving(self):
        self.replies = [reply(stdout=GOOD), reply(stdout=GOOD)]
        self.assertTrue(r._resolve("ddddddddddd")[0])
        self.assertTrue(r._languages_dirty)
        with mock.patch.object(r, "LANGUAGES_FILE", os.devnull + ".nowhere/x"):
            r._save_languages()
        self.assertTrue(r._languages_dirty, "a failed save is still unsaved")
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(r, "LANGUAGES_FILE", os.path.join(folder, "l.json")):
            r._save_languages()
            self.assertFalse(r._languages_dirty)
            r._resolve("ddddddddddd")  # the same answer again is nothing new
            self.assertFalse(r._languages_dirty)

    def test_an_unreadable_language_file_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "l.json")
            with open(path, "w") as handle:
                handle.write("{not json")
            with mock.patch.object(r, "LANGUAGES_FILE", path):
                r._load_languages()
                r._remember_language("eeeeeeeeeee", "fr")
                r._save_languages()
                self.assertEqual(open(path).read(), "{not json")
            with self.assertRaises(r.HTTPException):
                r.languages()

    def test_a_passing_error_is_forgiven_sooner_than_a_dead_clip(self):
        self.replies = [reply(1, stderr="ERROR: HTTP Error 503"), reply(1, stderr=PRIVATE)]
        r._resolve("fffffffffff")
        r._resolve("ggggggggggg")
        self.assertLess(r._failed["fffffffffff"], r._failed["ggggggggggg"] - 3600)

    def test_an_alert_that_failed_to_send_is_sent_at_the_next_look(self):
        self.replies = [reply(1, stderr=BOT), reply(1, stderr=BOT)]
        sent = []
        with mock.patch.object(r, "_notify", lambda m: sent.append(m) or len(sent) > 1):
            r._check_extractor()
            r._check_extractor()
        self.assertEqual(len(sent), 2)
        self.assertNotIn("again", sent[1])

    def test_warming_goes_round_the_dial_one_clip_at_a_time(self):
        clip = lambda i: {"id": "id%08d" % i, "duration": 600}  # noqa: E731
        r._dial["channels"] = [{"streams": [clip(c * 10), clip(c * 10 + 1)]} for c in range(3)]
        self.addCleanup(r._dial.update, channels=[])
        seen, cursor = [], 0
        for _ in range(6):
            video_id, cursor = r._next_to_warm(1000, cursor)
            seen.append(video_id)
            r._remember(video_id, {"sd": {"expires": FUTURE}})
        self.assertEqual(len(set(seen)), 6)  # every clip on air, none twice
        self.assertIsNone(r._next_to_warm(1000, cursor))

    def test_the_saved_place_is_a_channel_so_a_shorter_list_skips_nobody(self):
        # Each channel: A until 23:25, the short S, a card, B at 23:30 (see test_timetable).
        # It wants three ids at 23:00 and one at 23:29, so the list of ids shrinks from 9 to 3.
        eleven_pm = 1798758000
        r._dial["channels"] = [
            {"number": n, "kind": "youtube", "rotation": "clock", "streams": [
                {"id": "%dA" % n, "duration": 2000, "skip": [[100, 600]]},
                {"id": "%dB" % n, "duration": 1500},
                {"id": "%dS" % n, "duration": 240}]} for n in (1, 2, 3)]
        self.addCleanup(r._dial.update, channels=[])
        with mock.patch.object(r, "_television_zone", lambda: r.datetime.timezone.utc):
            self.assertEqual(len(r._wanted_now(eleven_pm)), 9)
            first, cursor = r._next_to_warm(eleven_pm, 0)
            second, cursor = r._next_to_warm(eleven_pm, cursor)
            self.assertEqual((first, second, cursor), ("1A", "2A", 2))  # on air first, one a channel
            self.assertEqual(r._wanted_now(eleven_pm + 29 * 60), ["1B", "2B", "3B"])
            third, cursor = r._next_to_warm(eleven_pm + 29 * 60, cursor)
            self.assertEqual((third, cursor), ("3B", 3))                # channel 3, not back to 1
            fourth, cursor = r._next_to_warm(eleven_pm + 29 * 60, cursor)
            self.assertEqual((fourth, cursor), ("1B", 1))               # and only then round again

    def test_a_channel_with_everything_warm_or_dead_is_passed_over(self):
        clip = lambda i: {"id": "id%08d" % i, "duration": 600}  # noqa: E731
        r._dial["channels"] = [{"streams": [clip(c * 10), clip(c * 10 + 1)]} for c in range(3)]
        self.addCleanup(r._dial.update, channels=[])
        r._remember("id00000010", {"sd": {"expires": FUTURE}})
        r._failed["id00000011"] = 1000 + 600
        self.assertEqual(r._next_to_warm(1000, 1), ("id00000020", 3))

    def test_a_failed_alert_command_is_reported(self):
        self.alerts = None  # the real _notify, below
        mock.patch.stopall()
        with mock.patch.dict(os.environ, {"YTV_ALERT_COMMAND": "false"}), \
                mock.patch.object(r, "print", create=True) as said:
            r._notify("x")
        self.assertIn("could not send", said.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
