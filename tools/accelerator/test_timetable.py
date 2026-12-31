"""The timetable the resolver warms by: the port of the app's half-hour schedule.

Run from this folder: python3 -m unittest test_timetable
The Kotlin under app/.../schedule/ is the source of truth. A slip here is the server warming
clips no television is showing, which is the fault this port exists to end.
"""
import datetime
import os
import sys
import unittest
import zoneinfo
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ytv_resolve as r  # noqa: E402

ZONE = zoneinfo.ZoneInfo("Australia/Brisbane")
UTC = datetime.timezone.utc
ELEVEN_PM = 1798758000  # 2026-12-31 23:00 UTC: the start of a broadcast day in that zone


def worked_channel(number=1, prefix=""):
    """A programme with a sponsor read, a second programme, and one short.

    A is 2000s with 100-600 skipped, so 1500 watched. From 23:00 it runs to 23:25; the gap to
    the half hour takes the short S (240s), not A itself nor B, which is due next; the last 60s
    is a card announcing B, which starts at 23:30.
    """
    return {"number": number, "kind": "youtube", "rotation": "clock", "streams": [
        {"id": prefix + "A", "duration": 2000, "skip": [[100, 600]]},
        {"id": prefix + "B", "duration": 1500},
        {"id": prefix + "S", "duration": 240},
    ]}


class TestSkipRanges(unittest.TestCase):

    def test_no_skip_returns_empty(self):
        stream = {"duration": 100, "skip": []}
        self.assertEqual(r._skip_ranges(stream), [])

    def test_no_skip_key_returns_empty(self):
        stream = {"duration": 100}
        self.assertEqual(r._skip_ranges(stream), [])

    def test_single_range_within_clip(self):
        stream = {"duration": 100, "skip": [[10, 30]]}
        self.assertEqual(r._skip_ranges(stream), [(10.0, 30.0)])

    def test_range_clamped_to_clip(self):
        stream = {"duration": 50, "skip": [[40, 80]]}
        self.assertEqual(r._skip_ranges(stream), [(40.0, 50.0)])

    def test_negative_start_clamped_to_zero(self):
        stream = {"duration": 50, "skip": [[-10, 20]]}
        self.assertEqual(r._skip_ranges(stream), [(0.0, 20.0)])

    def test_overlapping_ranges_merged(self):
        stream = {"duration": 100, "skip": [[10, 30], [20, 50]]}
        self.assertEqual(r._skip_ranges(stream), [(10.0, 50.0)])

    def test_end_leq_start_dropped(self):
        stream = {"duration": 100, "skip": [[30, 30]]}
        self.assertEqual(r._skip_ranges(stream), [])

    def test_end_lt_start_dropped(self):
        stream = {"duration": 100, "skip": [[50, 20]]}
        self.assertEqual(r._skip_ranges(stream), [])

    def test_short_pair_dropped(self):
        stream = {"duration": 100, "skip": [[10]]}
        self.assertEqual(r._skip_ranges(stream), [])

    def test_nan_range_dropped(self):
        nan = float("nan")
        stream = {"duration": 100, "skip": [[nan, 50]]}
        self.assertEqual(r._skip_ranges(stream), [])

    def test_multiple_ranges_sorted_and_merged(self):
        stream = {"duration": 200, "skip": [[50, 70], [10, 20], [60, 90]]}
        result = r._skip_ranges(stream)
        self.assertEqual(result, [(10.0, 20.0), (50.0, 90.0)])


class TestWatchDuration(unittest.TestCase):

    def test_no_skips_returns_raw_duration(self):
        stream = {"duration": 120, "skip": []}
        self.assertEqual(r._watch_duration(stream), 120)

    def test_no_skip_key_returns_raw_duration(self):
        stream = {"duration": 95}
        self.assertEqual(r._watch_duration(stream), 95)

    def test_single_skip_reduces_duration(self):
        stream = {"duration": 100, "skip": [[10, 30]]}
        self.assertEqual(r._watch_duration(stream), 80)

    def test_whole_clip_skipped_gives_zero(self):
        stream = {"duration": 50, "skip": [[0, 50]]}
        self.assertEqual(r._watch_duration(stream), 0)

    def test_skip_exceeding_duration_gives_zero(self):
        stream = {"duration": 30, "skip": [[0, 100]]}
        self.assertEqual(r._watch_duration(stream), 0)

    def test_multiple_skips_summed(self):
        stream = {"duration": 200, "skip": [[10, 20], [50, 70]]}
        self.assertEqual(r._watch_duration(stream), 170)

    def test_result_is_int(self):
        stream = {"duration": 100, "skip": [[10, 30]]}
        result = r._watch_duration(stream)
        self.assertIsInstance(result, int)


class TestMix(unittest.TestCase):

    def test_returns_within_64_bits(self):
        result = r._mix(0)
        self.assertGreaterEqual(result, 0)
        self.assertLess(result, 1 << 64)

    def test_accepts_negative_input(self):
        result = r._mix(-1)
        self.assertGreaterEqual(result, 0)
        self.assertLess(result, 1 << 64)

    def test_deterministic(self):
        self.assertEqual(r._mix(42), r._mix(42))

    def test_different_inputs_differ(self):
        self.assertNotEqual(r._mix(1), r._mix(2))

    def test_large_positive_input(self):
        result = r._mix(2**63)
        self.assertGreaterEqual(result, 0)
        self.assertLess(result, 1 << 64)

    def test_is_splitmix64(self):
        # The published first output of SplitMix64 from a zero state: the same bits Kotlin's
        # HalfHourSchedule.mix(0) gives, read unsigned.
        self.assertEqual(r._mix(0), 0xE220A8397B1DCDAF)


class TestOnAirAndNext(unittest.TestCase):

    def test_empty_streams_returns_empty_list(self):
        channel = {"number": 1, "kind": "youtube", "rotation": "clock", "streams": []}
        result = r._on_air_and_next(channel, 0, ZONE)
        self.assertEqual(result, [])

    def test_no_streams_key_returns_empty_list(self):
        channel = {"number": 1, "kind": "youtube", "rotation": "clock"}
        result = r._on_air_and_next(channel, 0, ZONE)
        self.assertEqual(result, [])

    def test_no_repeated_indices(self):
        streams = [
            {"duration": 1800, "skip": [], "id": "a"},
            {"duration": 1800, "skip": [], "id": "b"},
            {"duration": 1800, "skip": [], "id": "c"},
        ]
        channel = {"number": 1, "kind": "youtube", "rotation": "clock", "streams": streams}
        result = r._on_air_and_next(channel, 0, ZONE)
        self.assertEqual(len(result), len(set(result)))

    def test_the_half_hour_schedule_with_a_sponsor_skip_a_filler_and_a_card(self):
        channel = worked_channel()
        ids = lambda at: [channel["streams"][i]["id"]  # noqa: E731
                          for i in r._on_air_and_next(channel, at, UTC)]
        self.assertEqual(ids(ELEVEN_PM), ["A", "S", "B"])            # on air, follows, NEXT
        self.assertEqual(ids(ELEVEN_PM + 1499), ["A", "S", "B"])     # A's last watched second
        self.assertEqual(ids(ELEVEN_PM + 25 * 60), ["S", "B"])       # the filler, then B
        self.assertEqual(ids(ELEVEN_PM + 29 * 60), ["B"])            # the card names B
        self.assertEqual(ids(ELEVEN_PM + 30 * 60)[0], "B")           # on the half hour

    def test_without_the_skip_the_programme_fills_its_slot_and_nothing_tops_it_up(self):
        channel = worked_channel()
        del channel["streams"][0]["skip"]
        # 2000s raw crosses the half hour, so at 23:25 A is still on where S was.
        self.assertEqual(r._on_air_and_next(channel, ELEVEN_PM + 25 * 60, UTC)[0], 0)

    def test_a_channel_off_the_clock_opens_on_its_first_clip_whatever_the_time(self):
        streams = [{"id": "x%d" % i, "duration": 600} for i in range(3)]
        channel = {"number": 1, "kind": "youtube", "streams": streams}
        for at in (0, 1000, ELEVEN_PM):
            self.assertEqual(r._on_air_and_next(channel, at, ZONE), [0, 1])
        channel["streams"] = streams[:1]
        self.assertEqual(r._on_air_and_next(channel, 1000, ZONE), [0])


class TestWantedFrom(unittest.TestCase):

    def test_leaves_out_streams_with_no_id(self):
        streams = [
            {"duration": 1800, "skip": [], "id": "vid1"},
            {"duration": 1800, "skip": []},
        ]
        channel = {"number": 1, "kind": "youtube", "rotation": "clock", "streams": streams}
        # Two half-hour programmes alternate, so both are wanted and only one has an id.
        self.assertEqual(r._wanted_from([channel], 0, ZONE), ["vid1"])

    def test_skips_channel_that_raises_without_losing_others(self):
        good_streams = [
            {"duration": 1800, "skip": [], "id": "good_vid"},
        ]
        good_channel = {"number": 2, "kind": "youtube", "rotation": "clock", "streams": good_streams}

        bad_channel = {"number": 1, "kind": "youtube", "rotation": "clock", "streams": [
            {"duration": 1800, "skip": [], "id": "bad_vid"},
        ]}

        original = r._on_air_and_next
        call_count = [0]

        def mock_on_air_and_next(channel, now, zone):
            call_count[0] += 1
            if channel["number"] == 1:
                raise ValueError("broken channel")
            return original(channel, now, zone)

        r._on_air_and_next = mock_on_air_and_next
        try:
            with mock.patch.object(r, "print", lambda *a, **k: None, create=True):
                result = r._wanted_from([bad_channel, good_channel], 0, ZONE)
        finally:
            r._on_air_and_next = original

        self.assertIn("good_vid", result)
        self.assertNotIn("bad_vid", result)

    def test_empty_channels_list_returns_empty(self):
        result = r._wanted_from([], 0, ZONE)
        self.assertEqual(result, [])

    def test_returns_list_of_ids(self):
        streams = [
            {"duration": 1800, "skip": [], "id": "abc123"},
            {"duration": 1800, "skip": [], "id": "def456"},
        ]
        channel = {"number": 1, "kind": "youtube", "rotation": "clock", "streams": streams}
        result = r._wanted_from([channel], 0, ZONE)
        self.assertIsInstance(result, list)
        for item in result:
            self.assertIsInstance(item, str)


class TheAppsOwnAnswers(unittest.TestCase):
    """The schedule here against answers the app itself wrote down.

    timetable_golden.json is written by the app's ServerTimetableTest.kt, which also fails if the
    app stops giving these answers: eight channels of the real dial, fourteen made to be awkward,
    and instants in five zones, two of them either side of a change of clocks. Per channel and
    instant it holds the stream on air, when it ends, the stream on then, and NEXT and its time;
    the first and the last two are what this file can be asked directly.
    """

    def test_on_air_and_next_are_the_apps(self):
        import json
        import zoneinfo
        folder = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(folder, "timetable_golden.json"), encoding="utf-8") as handle:
            golden = json.load(handle)
        channels = [c for c in golden["dial"]["channels"] if c.get("kind") == "youtube"]
        compared, wrong = 0, []
        for ask, answers in zip(golden["asks"], golden["answers"]):
            zone = zoneinfo.ZoneInfo(ask["zone"])
            for now, row in zip(ask["moments"], answers):
                for channel, expected in zip(channels, row):
                    if channel.get("rotation") != "clock":
                        continue
                    schedule = r._schedule_for(channel)
                    upcoming = schedule.up_next(now, zone)
                    on_air = schedule.on_air(now, zone, upcoming)
                    got = [-1 if on_air is None else on_air] + list(upcoming or (-1, -1))
                    compared += 1
                    if got != [expected[0], expected[3], expected[4]]:
                        wrong.append((ask["zone"], now, channel["number"], expected, got))
        self.assertEqual(wrong[:5], [], "%d of %d differ from the app" % (len(wrong), compared))
        self.assertGreater(compared, 2500)


if __name__ == "__main__":
    unittest.main()
