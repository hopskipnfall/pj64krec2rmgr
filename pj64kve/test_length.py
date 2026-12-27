#!/usr/bin/env python3
"""Tests for the length check around pauses and players standing still (no private files needed)."""
import os
import random
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "pj64k-archive")]
import coverage  # noqa: E402
import rmgr  # noqa: E402
import testutil  # noqa: E402
import verdict  # noqa: E402

START = 0x10000000
OPEN, GO = 100, 490         # the recorder opens the match 390 frames before GO


def word(rnd):
    return (rnd.randrange(1, 100) << 8) | rnd.randrange(1, 100)


class Tape:
    """The part of tape.Tape that classify_match uses."""
    num_players = 2
    game_name = "Nintendo All-Star! Dairantou Smash Brothers"
    epoch = 1
    events = ()


class Session:
    """A match of ``frames`` frames and the tape it came from. pauses: {match frame: paused frames}."""

    def __init__(self, frames=6000, pauses=None, still=(), tail_moving=0, record=None, seed=1, late_start=False):
        rnd = random.Random(seed)
        self.words = [[0 if any(a <= f < b for a, b in still) else word(rnd) for _ in range(2)] for f in range(frames)]
        rows = [[0, 0] for _ in range(GO)]
        for f, w in enumerate(self.words):
            for i in range((pauses or {}).get(f, 0)):
                rows.append([START if i in (0, pauses[f] - 1) else 0, 0])
            rows.append(list(w))
        rows += [[word(rnd), word(rnd)] for _ in range(tail_moving)]
        press = (900, 1000) if late_start else (400, 440)
        rows += [[START if i in press else 0, 0] for i in range(1500)]
        self.rows = rows
        self.record = record or frames

    def match(self):
        n = self.record
        m = rmgr.parse(testutil.build_rmgr(frames=n))
        for p in range(2):
            m.inputs[p] = [(f, (self.words[f][p] >> 16) & 0xFFFF, (self.words[f][p] >> 8) & 0xFF,
                            self.words[f][p] & 0xFF) for f in range(min(n, len(self.words)))]
        m.header.recorded_at_ms = 1000 + round(OPEN * 1000 / 60)
        return m

    def classify(self, drops=()):
        with mock.patch.object(verdict, "tape_markers", return_value=(list(drops), len(self.rows))):
            return verdict.classify_match(self.match(), Tape(), 1, rows=self.rows)


class Pauses(unittest.TestCase):
    def check(self, pauses):
        r = Session(pauses=pauses).classify()
        d = r["details"]
        self.assertNotIn("go_not_aligned", r["reasons"], d)
        self.assertNotIn("length_mismatch", r["reasons"], d)
        self.assertLess(abs(d["length_diff"]), 120)
        return d

    def test_no_pause(self):
        d = self.check({})
        self.assertEqual(d["go_idx"], GO)
        self.assertNotIn("pauses", d)

    def test_early_pause_no_longer_hides_the_start(self):
        d = self.check({300: 500})
        self.assertEqual((d["go_idx"], d["pauses"]), (GO, [[300, 500]]))

    def test_late_long_pause_is_not_the_end_of_the_match(self):
        self.assertEqual(self.check({3000: 4000})["pauses"], [[3000, 4000]])

    def test_several_pauses(self):
        self.assertEqual(self.check({200: 90, 2000: 700, 4511: 41})["pauses"], [[200, 90], [2000, 700], [4511, 41]])

    def test_short_match_with_exactly_a_tenth_of_its_blocks_missed(self):
        r = Session(frames=301, pauses={135: 500}).classify()
        self.assertNotIn("go_not_aligned", r["reasons"], r["details"]["go_basis"])

    def test_pause_right_after_go(self):
        d = self.check({5: 2500})
        self.assertEqual(d["go_idx"], GO + 2500)

    def test_a_drop_after_a_long_pause_still_counts(self):
        s = Session(pauses={3000: 4000})
        self.assertIn("player_drop", s.classify([(GO + 9000, 0, b"x")])["reasons"])
        self.assertNotIn("player_drop", s.classify([(GO + 10200, 0, b"x")])["reasons"])

    def test_a_drop_during_an_opening_pause_counts(self):
        for pause in (2500, 4000):
            s = Session(pauses={5: pause})
            self.assertIn("player_drop", s.classify([(GO + 1000, 0, b"x")])["reasons"], pause)

    def test_quitting_from_a_second_pause_is_still_seen(self):
        # START is also down on the last live frame before the first pause; the second pause ends in A+B+Z+R
        s = Session(pauses={5700: 200}, tail_moving=5000)
        s.words[5699][0] |= START
        s.rows[GO + 5699][0] |= START
        quit_at = GO + 6000 + 200
        for i in range(100):
            s.rows[quit_at + i] = [START if i == 0 else 0xE0100000 if i >= 60 else 0, 0]
        d = s.classify()["details"]
        self.assertEqual(d["expected_mode"], "abort", d)
        self.assertLess(abs(d["length_diff"]), 60)

    def test_only_pauses_inside_the_counted_length_cover_tape(self):
        rnd = random.Random(4)
        rows = [[word(rnd), word(rnd)] for _ in range(30000)]
        m = {"open_idx": 0, "go_idx": 0, "frames": 20000, "expected_frames": 6000}
        self.assertEqual(coverage.measure(rows, 2, [m]), coverage.measure(rows, 2, [dict(m, pauses=[[15000, 9000]])]))

    def test_another_matchs_inputs_are_not_followed(self):
        s = Session()
        s.words = Session(seed=2).words
        self.assertIn("go_not_aligned", s.classify()["reasons"])

    def test_paused_time_counts_as_covered(self):
        rnd = random.Random(3)
        rows = [[word(rnd), word(rnd)] for _ in range(12000)]
        m = {"open_idx": 0, "go_idx": 0, "frames": 6000, "expected_frames": 6000}
        self.assertGreater(coverage.measure(rows, 2, [m])["uncovered_s"], 60)
        self.assertEqual(coverage.measure(rows, 2, [dict(m, pauses=[[100, 6000]])])["uncovered_s"], 0)


class QuickRematches(unittest.TestCase):
    """The first match's estimate (frames - length_diff) runs on to the end of the match after it."""

    @staticmethod
    def entries(**second):
        first = {"match": 1, "category": "doubtful", "reasons": ["length_mismatch"], "flags": [], "end_reason": 1,
                 "open_idx": 610, "go_idx": 1000, "frames": 5000, "length_diff": -7400, "pauses": None,
                 "length_recheck": None}
        nxt = dict(first, match=2, category="good", reasons=[], open_idx=6500, go_idx=6900, frames=6500, length_diff=10)
        return [first, dict(nxt, **second)]

    def cleared(self, entries):
        verdict.clear_quick_rematches(entries)
        return "length_mismatch" not in entries[0]["reasons"]

    def test_cleared_when_the_rematch_ends_where_the_estimate_does(self):
        e = self.entries()
        self.assertTrue(self.cleared(e))
        self.assertEqual((e[0]["category"], e[0]["length_recheck"]), ("good", {"result": "cleared", "rematch": 2}))

    def test_the_end_must_agree(self):
        for frames, ok in ((5310, True), (5290, False), (7090, True), (7110, False)):     # -1200 to +600
            self.assertEqual(self.cleared(self.entries(frames=frames)), ok, frames)

    def test_pauses_in_the_rematch_count(self):
        self.assertTrue(self.cleared(self.entries(frames=4500, pauses=[[100, 2000]])))

    def test_any_sign_of_trouble_in_the_rematch_keeps_it(self):
        for change in ({"reasons": ["desync_heuristic"], "category": "doubtful"}, {"flags": ["desync_possible"]},
                       {"reasons": ["length_mismatch"], "category": "doubtful"}, {"category": "skipped"},
                       {"end_reason": 2}, {"go_idx": None}, {"open_idx": None}, {"open_idx": 13400}):
            self.assertFalse(self.cleared(self.entries(**change)), change)

    def test_any_other_sign_of_trouble_in_the_match_itself_keeps_it(self):
        for change in ({"reasons": ["length_mismatch", "desync_heuristic"]}, {"flags": ["desync_possible"]},
                       {"end_reason": 2}, {"length_diff": 7400}):
            e = self.entries()
            e[0].update(change)
            self.assertFalse(self.cleared(e), change)

    def test_no_later_match(self):
        self.assertFalse(self.cleared(self.entries()[:1]))

    def test_one_of_the_two_must_have_been_checked_for_a_desync(self):
        for first, second, ok in ((True, True, False), (True, False, True), (False, True, True)):
            e = self.entries(unverified=second)
            e[0]["unverified"] = first
            self.assertEqual(self.cleared(e), ok, (first, second))

    def test_the_matchs_own_pauses_count(self):
        e = self.entries()
        e[0].update(frames=3000, pauses=[[100, 2000]])
        self.assertTrue(self.cleared(e))
        e = self.entries()
        e[0].update(pauses=[[100, 2000]])       # the estimate is now 2000 frames past the rematch's end
        self.assertFalse(self.cleared(e))

    def test_a_bad_match_in_between_is_not_skipped(self):
        e = self.entries(reasons=["desync_heuristic"], category="doubtful")
        e[0]["length_diff"] = -14400
        e.append(dict(e[1], match=3, category="good", reasons=[], open_idx=13900, go_idx=14300, frames=6100))
        self.assertFalse(self.cleared(e))

    def test_a_playback_that_ended_badly_stays_doubtful_for_that_only(self):
        e = self.entries(reasons=["abnormal_playback_end"], category="doubtful")
        e[0]["reasons"].append("abnormal_playback_end")
        self.assertTrue(self.cleared(e))
        self.assertEqual((e[0]["category"], e[0]["reasons"]), ("doubtful", ["abnormal_playback_end"]))

    def test_two_quick_rematches_in_a_row(self):
        e = self.entries(reasons=["length_mismatch"], category="doubtful", length_diff=-7000)
        e[0]["length_diff"] = -14400
        e.append(dict(e[1], match=3, category="good", reasons=[], open_idx=13900, go_idx=14300, frames=6100, length_diff=0))
        self.assertTrue(self.cleared(e))
        self.assertEqual([m["category"] for m in e], ["good"] * 3)
        self.assertEqual(e[0]["length_recheck"]["rematch"], 3)


class Lengths(unittest.TestCase):
    def test_players_standing_still_is_not_the_end(self):
        r = Session(still=[(1500, 2300)]).classify()
        self.assertLess(r["details"]["expected_frames"], 1600)
        self.assertNotIn("length_mismatch", r["reasons"])
        self.assertEqual(r["details"]["length_recheck"]["result"], "cleared")

    def test_a_replay_that_runs_on_past_the_end_is_flagged(self):
        s = Session(frames=9000, still=[(3000, 3800)], record=7000)     # 7000 is in the middle of other play
        self.assertIn("length_mismatch", s.classify()["reasons"])

    def test_18_s_too_short_passes_and_22_s_does_not(self):
        for tail, flagged in ((1080, False), (1320, True)):
            r = Session(tail_moving=tail, late_start=True).classify()
            self.assertLess(abs(r["details"]["length_diff"] + tail), 60)
            self.assertEqual("length_mismatch" in r["reasons"], flagged, tail)

    def test_missing_tape_row_does_not_search_forever(self):
        s = Session(frames=9000, tail_moving=60000)
        del s.rows[GO + 5000]
        began = time.monotonic()
        s.classify()
        self.assertLess(time.monotonic() - began, 20)

    def test_empty_tape(self):
        self.assertEqual(verdict.follow_inputs([], Session().match(), 0, 0)[0], None)

    def test_raw_data_inputs_are_read(self):
        def block(flag, body):
            return (bytes([0x10, flag, 0, 0]) + body).ljust(24, b"\0")
        plain = block(0x20, bytes(8) + b"\x80\x10\x05\xfb")
        raw = block(0x21, b"\x01\x04\x01\x80\x10\x05\xfb")
        status = block(0x21, b"\x01\x03\x00\x05\x00\x02\x00")     # asks what is plugged in: no buttons
        sync = block(0x25, b"\x01\x04\x01\x80\x10\x05\xfb")
        t = Tape()
        t.events = [verdict.tapemod.Values(plain + raw), verdict.tapemod.Values(status + sync)]
        self.assertEqual(verdict.tape_words(t), [[0x801005FB, 0x801005FB], [0, 0]])


if __name__ == "__main__":
    unittest.main()
