#!/usr/bin/env python3
"""Tests for how many signs of a desync it takes (no private files needed)."""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "pj64k-archive")]
import inspect_signals  # noqa: E402
import run_krec  # noqa: E402
import verdict  # noqa: E402
from test_length import Session  # noqa: E402


def analyse(*deaths, n=2600):
    """deaths: (frame, port, percent, opponent's state). Hits go on until frame 2000."""
    return inspect_signals.analyse({
        "id": "x", "y": None, "df": None, "n": n, "grabs": [], "moves": [], "attacks": [], "spawns": [], "pos": [],
        "ledgeW": None, "dmg": [{"f": f, "p": f // 100 % 2, "d": 5} for f in range(100, 2000, 100)],
        "deaths": [{"f": f, "p": p, "pct": pct, "opp": opp} for f, p, pct, opp in deaths]})


class Signs(unittest.TestCase):
    def check(self, r, verdict_, signals):
        self.assertEqual((r["verdict"], r["region_signals"]), (verdict_, signals))

    def test_one_sign_is_only_possible(self):
        self.check(analyse((2300, 0, 3, 20)), "possible", ["low_damage_death"])

    def test_both_players_dying_together_is_one_sign(self):
        self.check(analyse((2300, 0, 80, 20), (2400, 1, 80, 5)), "possible", ["unprovoked_death", "double_death"])

    def test_two_signs_are_a_desync(self):
        self.check(analyse((2300, 0, 3, 5)), "desync", ["low_damage_death", "unprovoked_death"])

    def test_no_sign_is_good(self):
        self.check(analyse((2300, 0, 80, 20)), "good", [])

    def test_only_a_desync_makes_a_match_doubtful(self):
        for v, reasons, flags in (("good", [], []), ("possible", [], ["desync_possible"]),
                                  ("desync", ["desync_heuristic"], [])):
            res = {"verdict": v, "region_signals": [], "region_start": 0, "onset_region": None}
            with mock.patch.object(inspect_signals, "analyse", return_value=res):
                r = Session().classify()
            self.assertEqual((r["reasons"], r["flags"]), (reasons, flags), v)
            self.assertEqual(r["category"], "doubtful" if reasons else "good")

    def test_the_heuristic_is_the_recorded_version(self):
        self.assertTrue(verdict.heuristic_is_frozen())

    def test_one_match_with_one_sign_still_asks_for_the_other_counter_factor(self):
        m = {"category": "doubtful", "reasons": ["length_mismatch"], "flags": ["desync_possible"],
             "length_diff": -3812, "end_reason": 1, "frames": 4000, "expected_frames": 7812}
        self.assertTrue(run_krec.wrong_cf_suspect([m])[0])
        self.assertFalse(run_krec.wrong_cf_suspect([dict(m, flags=[])])[0])

    def test_a_match_with_one_sign_does_not_keep_a_suspect_first_pass(self):
        clean = {"match": 1, "category": "good", "reasons": [], "flags": []}
        one_sign = dict(clean, flags=["desync_possible"])
        doubtful = dict(clean, category="doubtful", reasons=["length_mismatch"])
        first = run_krec.outcome_of([one_sign], "completed")
        self.assertTrue(run_krec.better(first, run_krec.outcome_of([clean, doubtful], "completed")))
        self.assertFalse(run_krec.better(first, run_krec.outcome_of([one_sign, one_sign], "completed")))


if __name__ == "__main__":
    unittest.main()
