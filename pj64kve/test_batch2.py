"""Tests for the second batch's pieces: session lists and ids, remote krec sources, the optional
krec/tape copies, the counter-factor retry and the disk guard. External parts are stubbed.
Run: python3 -I pj64kve/test_batch2.py"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "pj64k-archive"))
import coverage  # noqa: E402
import run_batch as rb  # noqa: E402
import run_krec as rk  # noqa: E402
import sessionlist as sl  # noqa: E402
import test_runner as tr  # noqa: E402
import verdict  # noqa: E402
from test_convert import GAME, block, inp, make_pj64k  # noqa: E402
from test_layouts import chat, drop, make_krc0, make_raw  # noqa: E402



def setUpModule():
    # rb.main() refuses to start without built DLLs, which these tests do not need
    patch = mock.patch.object(rk, "dll_problems", return_value=[])
    patch.start()
    unittest.addModuleCleanup(patch.stop)


STAMP = 0x64F9B0EF
NOTHING_UNPLAYED = {"gameplay_s": 0, "uncovered_s": 0, "uncovered": []}


def sha_of(b):
    import hashlib
    return hashlib.sha256(b).hexdigest()


def sess(records=None, **kw):
    return records if records is not None else [inp(block(), block())]


class SessionListTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="sl-")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def put(self, name, data):
        with open(os.path.join(self.d, name), "wb") as f:
            f.write(data)

    def test_ids_and_header_fields(self):
        self.assertEqual(sl.session_id("KRC1", 0x5F2D72AE, 1, 2, "5f2d72ae0102.krec"), "5f2d72ae0102")
        self.assertEqual(sl.session_id("KRC1-raw", 0x5F2D72AE, 1, 2, "5f2d72ae0102.krec"), "5f2d72ae0102")
        k0 = sl.session_id("KRC0", STAMP, 2, 3, "64F9B0EF_NintendoAllStarDairantouSmashBrothe.krec")
        self.assertEqual(k0, "64f9b0ef0203")
        self.assertRegex(k0, sl.ID_RE.pattern)
        # a KRC1 file with an odd name also gets the header's id
        self.assertEqual(sl.session_id("KRC1", STAMP, 1, 2, "copy of x.krec"), "64f9b0ef0102")

    def test_scan_keeps_readable_vanilla_j_with_values(self):
        self.put("64F9B0EF_NintendoAllStarDairantouSmashBrothe.krec", make_krc0(sess(), local=2, players=2, stamp=STAMP))
        self.put("5f367ba70202.krec", make_raw(sess(), local=2, stamp=0x5F367BA7))
        self.put("60aaaaaa0102.krec", make_pj64k(sess(), stamp=0x60AAAAAA))
        self.put("empty.krec", b"")
        self.put("5fe8951e0202.krec", make_raw([], stamp=0x5FE8951E))                      # no values
        self.put("remix.krec", make_krc0(sess(), game="SmashRemix0.9.7"))
        self.put("badsize.krec", make_pj64k([inp(block())], players=2))                   # 24 bytes, 2 players
        self.put("trunc.krec", make_raw([])[:0x200] + b"\x40\x42\x0f\x00")
        sessions, excluded = sl.scan(self.d, host="otherbox")
        self.assertEqual(sorted(e["id"] for e in sessions), ["5f367ba70202", "60aaaaaa0102", "64f9b0ef0202"])
        k0 = [e for e in sessions if e["layout"] == "KRC0"][0]
        self.assertEqual((k0["local"], k0["players"], k0["stamp"], k0["frames"]), (2, 2, STAMP, 1))
        self.assertEqual(k0["file"], "64F9B0EF_NintendoAllStarDairantouSmashBrothe.krec")
        self.assertEqual(k0["source"]["host"], "otherbox")
        self.assertEqual(len(k0["sha256"]), 64)
        why = {x["file"]: x["reason"] for x in excluded}
        self.assertEqual(why["empty.krec"], "empty file")
        self.assertEqual(why["5fe8951e0202.krec"], "no values records")
        self.assertEqual(why["remix.krec"], "other game")
        self.assertIn("input record of 24 bytes for 2 players", why["badsize.krec"])
        self.assertIn("truncated", why["trunc.krec"])

    def test_merge_orders_by_date_makes_ids_unique_and_drops_same_bytes(self):
        a = make_krc0(sess(), stamp=STAMP)
        b = make_krc0([inp(block(b"\x01\0\0\0"), block())], stamp=STAMP)       # same id, other bytes
        self.put("64F9B0EF_NintendoAllStarDairantouSmashBrothe.krec", a)
        os.makedirs(os.path.join(self.d, "sub"))
        with open(os.path.join(self.d, "sub", "64F9B0EF_NintendoAllStarDairantouSmashBrotheX.krec"), "wb") as f:
            f.write(b)
        self.put("copy.krec", a)                                                # same bytes as the first
        self.put("5f367ba70202.krec", make_raw(sess(), local=2, stamp=0x5F367BA7))
        part = dict(zip(("sessions", "excluded"), sl.scan(self.d)))
        out = sl.merge([part])
        ids = [e["id"] for e in out["sessions"]]
        self.assertEqual(ids[0], "5f367ba70202")                                # oldest first
        self.assertEqual(len(ids), 3)
        self.assertEqual(len(set(ids)), 3)
        self.assertTrue(all(i.startswith("64f9b0ef0102-") for i in ids[1:]), ids)
        self.assertEqual(out["totals"]["sessions"], 3)
        self.assertEqual(out["totals"]["excluded_reasons"], {"same bytes as another file": 1})
        self.assertEqual(out["totals"]["by_layout"], {"KRC0": 2, "KRC1-raw": 1})
        self.assertEqual([e["stamp"] for e in out["sessions"]], sorted(e["stamp"] for e in out["sessions"]))

    def test_cli_roundtrip_and_load_entries(self):
        self.put("5f367ba70202.krec", make_raw(sess(), local=2, stamp=0x5F367BA7))
        self.put("64F9B0EF_NintendoAllStarDairantouSmashBrothe.krec", make_krc0(sess(), stamp=STAMP))
        p1, p2 = os.path.join(self.d, "p.json"), os.path.join(self.d, "s.json")
        self.assertEqual(sl.main(["scan", self.d, "--out", p1, "--host", "otherbox"]), 0)
        self.assertEqual(sl.main(["merge", p1, "--out", p2]), 0)
        ids, sources = rb.load_entries(p2)
        self.assertEqual(ids, ["5f367ba70202", "64f9b0ef0102"])
        self.assertEqual(sources["64f9b0ef0102"]["file"], "64F9B0EF_NintendoAllStarDairantouSmashBrothe.krec")
        self.assertEqual(sources["64f9b0ef0102"]["host"], "otherbox")
        # the older list formats still load
        with open(os.path.join(self.d, "l.json"), "w") as f:
            json.dump(["a", "b"], f)
        self.assertEqual(rb.load_entries(os.path.join(self.d, "l.json")), (["a", "b"], {}))
        with open(os.path.join(self.d, "l.txt"), "w") as f:
            f.write("a\nb\n")
        self.assertEqual(rb.load_sessions(os.path.join(self.d, "l.txt")), ["a", "b"])


class CfRuleTests(unittest.TestCase):
    @staticmethod
    def m(cat="good", reasons=(), diff=10, end=1):
        return {"category": cat, "reasons": list(reasons), "length_diff": diff, "end_reason": end}

    def test_single_checkable_match_far_off_and_desync_fires(self):
        one = self.m("doubtful", ["length_mismatch", "desync_heuristic"], -3812)
        s, why = rk.wrong_cf_suspect([one])
        self.assertTrue(s, why)
        self.assertIn("only length-checked match", why)
        self.assertTrue(rk.wrong_cf_suspect([one, self.m("doubtful", ["no_results_screen"], None, end=0)])[0])
        # without a sign of a desync, or less than 1000 frames off, one match is not enough
        self.assertFalse(rk.wrong_cf_suspect([self.m("doubtful", ["length_mismatch"], -3812)])[0])
        self.assertFalse(rk.wrong_cf_suspect([self.m("doubtful", ["length_mismatch", "desync_heuristic"], 900)])[0])

    def test_assessment_states(self):
        far = self.m("doubtful", ["length_mismatch", "desync_heuristic"], -5000)
        a = rk.cf_assess
        self.assertEqual(a([far, far], cf=2)["state"], "replay")
        self.assertEqual(a([far, far], cf=2, settled=True)["state"], "not_checkable")
        self.assertIn("mupen", a([far, far], cf=2, settled=True)["why"])
        r = a([far, far], cf=2, retry=False)
        self.assertEqual((r["state"], r["suspect"]), ("not_checkable", False))
        self.assertIn("retry is off", r["why"])
        self.assertIn("no alternative", a([far, far], cf=3)["why"])
        self.assertEqual(a([], cf=2)["why"], "no matches recorded")
        self.assertEqual(a([self.m(), self.m()], cf=2)["state"], "checked")
        self.assertEqual(a([self.m(end=0)], cf=2)["state"], "not_checkable")
        self.assertIn("could be length-checked", a([self.m(end=0)], cf=2)["why"])
        self.assertEqual(a([self.m()], status="error", cf=2)["state"], "not_checkable")

    def test_fires_on_most_matches_far_off_their_length(self):
        bad = self.m("doubtful", ["length_mismatch", "desync_heuristic"], -5000)
        s, why = rk.wrong_cf_suspect([bad, bad, bad, self.m()])
        self.assertTrue(s, why)
        self.assertIn("3 of 4", why)

    def test_does_not_fire_on_ordinary_doubtful_matches(self):
        bad = self.m("doubtful", ["length_mismatch"], 700)                  # off, but not 1000 frames
        self.assertFalse(rk.wrong_cf_suspect([bad, bad, bad])[0])
        far = self.m("doubtful", ["length_mismatch"], -5000)
        self.assertFalse(rk.wrong_cf_suspect([far, self.m(), self.m()])[0])      # 1 of 3
        self.assertFalse(rk.wrong_cf_suspect([far])[0])                           # a single match proves nothing
        self.assertFalse(rk.wrong_cf_suspect([far, far, self.m(), self.m(), self.m()])[0])   # 2 of 5
        self.assertFalse(rk.wrong_cf_suspect([])[0])

    def test_matches_that_did_not_end_normally_are_not_evidence(self):
        for extra in (dict(end=0), dict(reasons=["length_mismatch", "player_drop"]),
                      dict(reasons=["length_mismatch", "go_not_aligned"]), dict(cat="skipped")):
            kw = dict(cat="doubtful", reasons=["length_mismatch"], diff=-5000)
            kw.update(extra)
            self.assertFalse(rk.wrong_cf_suspect([self.m(**kw)] * 4)[0], extra)

    def test_other_cf_and_better(self):
        self.assertEqual((rk.OTHER_CF[1], rk.OTHER_CF[2], rk.OTHER_CF.get(3)), (2, 1, None))
        a = dict(status="completed", good=1, doubtful=3)
        self.assertTrue(rk.better(a, dict(status="completed", good=2, doubtful=3)))
        self.assertFalse(rk.better(a, dict(status="completed", good=1, doubtful=2)))      # fewer doubtful is not enough
        self.assertFalse(rk.better(a, dict(status="completed", good=0, doubtful=0)))      # nothing is not better
        self.assertFalse(rk.better(a, dict(status="completed", good=1, doubtful=3)))
        self.assertFalse(rk.better(a, dict(status="error", good=9, doubtful=0)))


@unittest.skipUnless(tr.HAVE, "needs the 67a0ba010102 krec and fixture")
class RunKrecSourceTests(unittest.TestCase):
    """run_krec with a remote-style source, the optional copies and the counter-factor retry."""

    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="b2-")
        self.src = tempfile.mkdtemp(prefix="b2src-")
        import convert
        data = open(tr.KREC, "rb").read()
        info, recs = convert.parse_pj64k(data)
        self.recs = recs
        self.name = "64F9B0EF_NintendoAllStarDairantouSmashBrothe.krec"
        self.krec0 = make_krc0(recs, players=info["players"], local=info["local"], stamp=info["stamp"],
                               game=info["game"])
        self.path = os.path.join(self.src, self.name)
        with open(self.path, "wb") as f:
            f.write(self.krec0)
        import hashlib
        self.sha = hashlib.sha256(self.krec0).hexdigest()
        self.sid = "64f9b0ef0102-1a2b3c"        # a collision id: hyphen and hex suffix
        self.source = {"host": "otherbox", "user": "someone", "path": "/remote/" + self.name,
                       "sha256": self.sha, "file": self.name}
        self.fetches = []

        def fake_fetch(source, dest_dir, log=None):
            if not source.get("host"):
                return source["path"], False
            self.fetches.append(dest_dir)
            os.makedirs(dest_dir, exist_ok=True)
            dest = os.path.join(dest_dir, os.path.basename(source["path"]))
            shutil.copy(self.path, dest)
            return dest, True
        self.patch = mock.patch.object(rk, "fetch_krec", fake_fetch)
        self.patch.start()
        # the stub records one or two matches of a long krec: the too-few-matches rule is tested on its own
        self.cov = mock.patch.object(rk.coverage, "measure", lambda rows, n, m: dict(NOTHING_UNPLAYED))
        self.cov.start()

    def tearDown(self):
        self.patch.stop()
        self.cov.stop()
        shutil.rmtree(self.out, ignore_errors=True)
        shutil.rmtree(self.src, ignore_errors=True)

    def sess_dir(self):
        return os.path.join(self.out, self.sid)

    def test_remote_krec_fetched_used_and_deleted_nothing_large_kept(self):
        L = tr.StubLauncher(["ok"])
        man = rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=self.source, keep_krec=False)
        self.assertEqual(man["status"], "completed", man)
        d = self.sess_dir()
        self.assertEqual(len(self.fetches), 1)
        self.assertEqual([f for f in os.listdir(d) if f.startswith(("work-", "fetch-"))], [])
        self.assertEqual([f for f in os.listdir(d) if f.endswith((".krec", ".tape"))], [])
        rmgrs = [f for f in os.listdir(d) if f.endswith(".rmgr")]
        self.assertEqual(len(rmgrs), 1)
        self.assertIn("-cf2-%s-1.rmgr" % self.sid, rmgrs[0])
        kj = json.load(open(os.path.join(d, "krec.json"), encoding="utf-8"))
        s = kj["session"]
        self.assertEqual(s["file"], self.name)
        self.assertEqual(s["source"]["sha256"], self.sha)
        self.assertEqual(s["source"]["path"], "/remote/" + self.name)
        self.assertEqual(s["source"]["host"], "otherbox")
        self.assertFalse(s["source"]["kept_in_output"])
        self.assertEqual(s["source"]["layout"], "KRC0")
        # local/players come from the header, not the id or the file name
        self.assertEqual((s["players"]["players"], s["players"]["local"]), (2, 1))
        self.assertNotIn("disagrees", " ".join(s["players"]["notes"]))
        sc = json.load(open(os.path.join(d, "sidecar.json"), encoding="utf-8"))
        self.assertEqual(sc["source"]["file"], self.name)
        self.assertEqual(sc["source"]["sha256"], self.sha)
        self.assertEqual(sc["session"], self.sid)
        self.assertEqual(sc["tape"]["players"], 2)
        self.assertEqual(sc["tape"]["local"], 1)
        self.assertEqual(rb.write_manifest_csv(self.out), 1)
        self.assertEqual(rb.write_names_tsv(self.out), 1)
        self.assertIn(self.sid, open(os.path.join(self.out, "NAMES.tsv"), encoding="utf-8").read())

    def test_krec_and_tape_copies_are_optional(self):
        L = tr.StubLauncher(["ok"])
        rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=self.source, keep_krec=True, keep_tape=True)
        files = os.listdir(self.sess_dir())
        self.assertIn(self.sid + ".krec", files)
        self.assertEqual(len([f for f in files if f.endswith(".tape")]), 1)

    def test_local_source_is_used_in_place_and_not_removed(self):
        L = tr.StubLauncher(["ok"])
        src = {"path": self.path, "sha256": self.sha, "file": self.name}
        man = rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=src, keep_krec=False)
        self.assertEqual(man["status"], "completed")
        self.assertEqual(self.fetches, [])
        self.assertTrue(os.path.exists(self.path))

    def test_wrong_sha_is_an_infrastructure_error_and_leaves_nothing(self):
        L = tr.StubLauncher(["ok"])
        man = rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=dict(self.source, sha256="0" * 64))
        self.assertEqual(man["status"], "infra_error")
        self.assertIn("sha256", man["error"])
        self.assertEqual(L.calls, [])
        self.assertEqual([f for f in os.listdir(self.sess_dir()) if f.startswith("work-")], [])

    def test_fetch_failure_is_infrastructure(self):
        def boom(source, dest_dir, log=None):
            raise rk.FetchError("krec fetch failed: ssh down")
        with mock.patch.object(rk, "fetch_krec", boom):
            man = rk.run_krec(self.sid, 1, self.out, None, launcher=tr.StubLauncher([]), source=self.source)
        self.assertEqual(man["status"], "infra_error")
        self.assertIn("ssh down", man["error"])

    # ---- counter factor retry ----

    class TwoMatchLauncher(tr.StubLauncher):
        """Like StubLauncher, but the run holds two matches."""

        def play(self, slot, tape_path, run_name, cf, max_seconds, log, wall_limit):
            r = super().play(slot, tape_path, run_name, cf, max_seconds, log, wall_limit)
            stem = os.path.basename(tape_path)[:-len(".tape")]
            if r.get("fetched") and os.path.exists(os.path.join(r["fetched"], "rmgr", stem + "-1.rmgr")):
                d = r["fetched"]
                shutil.copy(os.path.join(d, "rmgr", stem + "-1.rmgr"), os.path.join(d, "rmgr", stem + "-2.rmgr"))
                txt = open(os.path.join(d, "rmgr", "RECORDER_DONE")).read().replace("files=1", "files=2")
                open(os.path.join(d, "rmgr", "RECORDER_DONE"), "w").write(txt)
            return r

        outcomes_kind = "ok"

    @staticmethod
    def fake_classify(good_at):
        """verdict.classify_match stand-in: matches of a tape at a counter factor in good_at are
        good, the others are far off their length."""
        real = verdict.classify_match

        def classify(path, tape, n, run=None, rows=None):
            v = real(path, tape, n, run=run, rows=rows)
            if isinstance(good_at, dict):          # {cf: [kind per match]}
                kind = good_at[tape.cf][(n - 1) % len(good_at[tape.cf])]
                if kind == "good":
                    v.update(category="good", reasons=[])
                    v["details"].update(end_reason=1, length_diff=5)
                elif kind == "skipped":
                    v.update(category="skipped", reasons=["cpu_player"])
                elif kind == "odd":
                    v.update(category="doubtful", reasons=["no_results_screen"])
                    v["details"].update(end_reason=0)
                else:
                    v.update(category="doubtful", reasons=["length_mismatch", "desync_heuristic"])
                    v["details"].update(end_reason=1, length_diff=-6000)
            elif tape.cf in good_at:
                v.update(category="good", reasons=[])
                v["details"].update(end_reason=1, length_diff=5)
            else:
                v.update(category="doubtful", reasons=["length_mismatch", "desync_heuristic"])
                v["details"].update(end_reason=1, length_diff=-6000)
            return v
        return classify

    def run_retry(self, good_at, outcomes=("ok", "ok"), cf_table=None, cf_retry=True):
        L = self.TwoMatchLauncher(list(outcomes))
        with mock.patch.object(verdict, "classify_match", self.fake_classify(good_at)):
            man = rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=self.source, keep_krec=False,
                              cf_retry=cf_retry, cf_table=cf_table)
        return man, L

    def test_retry_plays_the_other_cf_and_keeps_the_better(self):
        man, L = self.run_retry(good_at={1})
        self.assertEqual([c["cf"] for c in L.calls], [2, 1])
        self.assertEqual(man["status"], "completed")
        self.assertEqual(man["cf"], 1)
        info = man["cf_retry"]
        self.assertEqual((info["first"]["cf"], info["second"]["cf"], info["kept_cf"]), (2, 1, 1))
        self.assertEqual((info["first"]["good"], info["second"]["good"]), (0, 2))
        self.assertIn("2 of 2", info["reason"])
        d = self.sess_dir()
        names = sorted(f for f in os.listdir(d) if f.endswith(".rmgr"))
        self.assertEqual(len(names), 2)
        self.assertTrue(all("-cf1-" in n for n in names), names)
        self.assertEqual([f for f in os.listdir(d) if f.startswith(("work-", "fetch-"))], [])
        sc = json.load(open(os.path.join(d, "sidecar.json"), encoding="utf-8"))
        self.assertEqual(sc["cf_retry"]["kept_cf"], 1)
        self.assertEqual(sc["cf"]["value"], 1)
        self.assertIn("looked wrong", sc["cf"]["source"])
        kj = json.load(open(os.path.join(d, "krec.json"), encoding="utf-8"))
        self.assertEqual(kj["session"]["cf"], 1)
        self.assertEqual(kj["session"]["cf_retry"]["kept_cf"], 1)
        self.assertEqual(json.load(open(os.path.join(d, "manifest.json")))["cf_retry"]["kept_cf"], 1)
        log = open(os.path.join(d, "run.log"), encoding="utf-8").read()
        self.assertIn("second pass at cf1 (kept)", log)

    def test_retry_that_is_not_better_keeps_the_first_pass(self):
        man, L = self.run_retry(good_at=set())          # wrong at both counter factors
        self.assertEqual([c["cf"] for c in L.calls], [2, 1])
        self.assertEqual(man["cf"], 2)
        self.assertEqual(man["cf_retry"]["kept_cf"], 2)
        names = [f for f in os.listdir(self.sess_dir()) if f.endswith(".rmgr")]
        self.assertTrue(names and all("-cf2-" in n for n in names), names)
        self.assertEqual([f for f in os.listdir(self.sess_dir()) if f.startswith("work-")], [])

    def test_failed_second_pass_keeps_the_first(self):
        man, L = self.run_retry(good_at={1}, outcomes=("ok", "timeout"))
        self.assertEqual(man["cf"], 2)
        self.assertEqual(man["status"], "completed")
        self.assertEqual(man["cf_retry"]["second"]["status"], "error")
        self.assertEqual(man["cf_retry"]["kept_cf"], 2)

    def test_second_pass_with_nothing_or_less_never_replaces_the_first(self):
        far = ["far"]
        cases = {"no matches": ("empty", {2: far, 1: far}),
                 "only skipped": ("ok", {2: far, 1: ["skipped"]}),
                 "fewer doubtful, none good": ("ok", {2: far, 1: ["odd"]}),
                 "equally bad": ("ok", {2: far, 1: far})}
        for name, (kind, spec) in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.out)
                os.makedirs(self.out)
                man, L = self.run_retry(good_at=spec, outcomes=("ok", kind))
                self.assertEqual([c["cf"] for c in L.calls], [2, 1])
                self.assertEqual(man["cf"], 2)
                self.assertEqual(man["status"], "completed")
                self.assertEqual(man["cf_retry"]["kept_cf"], 2)
                names = [f for f in os.listdir(self.sess_dir()) if f.endswith(".rmgr")]
                self.assertEqual(len(names), 2, names)
                self.assertTrue(all("-cf2-" in n for n in names), names)
                sc = json.load(open(os.path.join(self.sess_dir(), "sidecar.json"), encoding="utf-8"))
                pm = sc["cf_retry"]
                self.assertEqual(len(pm["first"]["per_match"]), 2)
                self.assertEqual(len(pm["second"]["per_match"]), 0 if kind == "empty" else 2)
                self.assertEqual(pm["first"]["per_match"][0]["reasons"], ["length_mismatch", "desync_heuristic"])
                self.assertEqual(sc["cf_check"]["state"], "replayed")

    def test_losing_pass_is_summarised_when_the_second_wins(self):
        man, L = self.run_retry(good_at={2: ["far"], 1: ["good"]})
        pm = man["cf_retry"]
        self.assertEqual(pm["kept_cf"], 1)
        self.assertEqual([m["category"] for m in pm["first"]["per_match"]], ["doubtful", "doubtful"])
        self.assertEqual([m["length_diff"] for m in pm["first"]["per_match"]], [-6000, -6000])
        self.assertEqual([m["category"] for m in pm["second"]["per_match"]], ["good", "good"])

    def test_second_pass_infrastructure_failure_is_infra_error_and_resumes_at_the_second_pass(self):
        man, L = self.run_retry(good_at={2: ["far"], 1: ["good"]}, outcomes=("ok", "infra"))
        self.assertEqual(man["status"], "infra_error")
        self.assertIn("second pass at cf1", man["error"])
        d = self.sess_dir()
        # the first pass's result is still there
        self.assertEqual(len([f for f in os.listdir(d) if f.endswith(".rmgr") and "-cf2-" in f]), 2)
        self.assertTrue(os.path.exists(os.path.join(d, rk.PENDING)))
        self.assertEqual(json.load(open(os.path.join(d, "manifest.json")))["status"], "infra_error")
        self.assertEqual([f for f in os.listdir(d) if f.startswith("work-")], [])
        # the next run goes straight to the second pass
        L2 = self.TwoMatchLauncher(["ok"])
        with mock.patch.object(verdict, "classify_match", self.fake_classify({2: ["far"], 1: ["good"]})):
            man2 = rk.run_krec(self.sid, 1, self.out, None, launcher=L2, source=self.source, keep_krec=False,
                               cf_retry=True)
        self.assertEqual([c["cf"] for c in L2.calls], [1])
        self.assertEqual(man2["status"], "completed")
        self.assertEqual(man2["cf"], 1)
        self.assertEqual(man2["cf_retry"]["first"]["cf"], 2)
        self.assertFalse(os.path.exists(os.path.join(d, rk.PENDING)))
        self.assertTrue(all("-cf1-" in f for f in os.listdir(d) if f.endswith(".rmgr")))

    def test_pending_is_ignored_for_another_krec(self):
        self.run_retry(good_at={2: ["far"], 1: ["good"]}, outcomes=("ok", "infra"))
        with open(os.path.join(self.sess_dir(), rk.PENDING)) as f:
            p = json.load(f)
        p["krec_sha256"] = "0" * 64
        json.dump(p, open(os.path.join(self.sess_dir(), rk.PENDING), "w"))
        L = self.TwoMatchLauncher(["ok", "ok"])
        with mock.patch.object(verdict, "classify_match", self.fake_classify({2: ["far"], 1: ["good"]})):
            rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=self.source, keep_krec=False, cf_retry=True)
        self.assertEqual([c["cf"] for c in L.calls], [2, 1])

    def test_stop_between_the_passes_is_infra_error_with_the_first_pass_kept(self):
        L = self.TwoMatchLauncher(["ok", "ok"])
        with mock.patch.object(verdict, "classify_match", self.fake_classify({2: ["far"], 1: ["good"]})):
            man = rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=self.source, keep_krec=False,
                              cf_retry=True, should_stop=lambda: bool(L.calls))     # asked during the first pass
        self.assertEqual([c["cf"] for c in L.calls], [2])
        self.assertEqual(man["status"], "infra_error")
        self.assertIn("stop requested", man["error"])
        self.assertTrue(os.path.exists(os.path.join(self.sess_dir(), rk.PENDING)))

    def test_cf_check_is_recorded_for_every_outcome(self):
        man, L = self.run_retry(good_at={2})
        self.assertEqual(man["cf_check"]["state"], "checked")
        sc = json.load(open(os.path.join(self.sess_dir(), "sidecar.json"), encoding="utf-8"))
        self.assertEqual(sc["cf_check"]["state"], "checked")
        kj = json.load(open(os.path.join(self.sess_dir(), "krec.json"), encoding="utf-8"))
        self.assertEqual(kj["session"]["cf_check"]["state"], "checked")
        man, L = self.run_retry(good_at=set(), cf_table={self.sid: 2})
        self.assertEqual(man["cf_check"]["state"], "not_checkable")
        self.assertIn("mupen", man["cf_check"]["why"])
        man, L = self.run_retry(good_at=set(), cf_retry=False)
        self.assertEqual(man["cf_check"]["state"], "not_checkable")
        man, L = self.run_retry(good_at={1}, outcomes=("ok", "ok"))
        self.assertEqual(man["cf_check"], {"state": "replayed", "why": man["cf_check"]["why"], "kept_cf": 1})
        rb.write_manifest_csv(self.out)
        import csv
        rows = list(csv.DictReader(open(os.path.join(self.out, "manifest.csv"), encoding="utf-8")))
        self.assertEqual(rows[0]["cf_check"], "replayed")
        self.assertEqual(rows[0]["cf_kept"], "1")
        self.assertEqual(rows[0]["source_file"], self.name)
        self.assertEqual(list(rows[0])[-5:], ["cf_check", "cf_check_why", "cf_kept", "source_file", "rom"])
        self.assertEqual(list(rows[0])[:21], rb.CSV_COLS[:21])

    def test_disk_full_anywhere_is_infrastructure(self):
        import errno
        with mock.patch.object(rk, "_write_json", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            man = rk.run_krec(self.sid, 1, self.out, None, launcher=tr.StubLauncher(["ok"]), source=self.source,
                              keep_krec=False)
        self.assertEqual(man["status"], "infra_error")
        self.assertIn("disk full", man["error"])
        self.assertEqual([f for f in os.listdir(self.sess_dir()) if f.startswith("work-")], [])
        self.assertTrue(rk.is_enospc(OSError(errno.ENOSPC, "x")))
        self.assertTrue(rk.is_enospc(rk.FetchError("krec fetch failed: rsync: write failed: No space left on device (28)")))
        self.assertFalse(rk.is_enospc(OSError(errno.EACCES, "x")))

    class KindLauncher(TwoMatchLauncher):
        """TwoMatchLauncher with more outcomes: "err2" (two matches, run rc 3: an error), "yield10"
        (two matches, the lease asked for a yield), and the usual "ok", "empty", "infra", "timeout"."""

        def play(self, slot, tape_path, run_name, cf, max_seconds, log, wall_limit):
            kind = self.outcomes[0]
            if kind in ("err2", "yield10"):
                self.outcomes[0] = "ok"
            r = super().play(slot, tape_path, run_name, cf, max_seconds, log, wall_limit)
            if kind == "err2":
                r["rc"] = 3
            elif kind == "yield10":
                with open(os.path.join(r["fetched"], "yield_rc"), "w") as f:
                    f.write("10\n")
            return r

    def run_three(self, outcomes, good_at, third_cf=1):
        """Two errored passes at cf2, then the batch's third attempt at cf1."""
        L = self.KindLauncher(list(outcomes))
        kw = dict(launcher=L, source=self.source, keep_krec=False, cf_retry=True)
        with mock.patch.object(verdict, "classify_match", self.fake_classify(good_at)):
            m1 = rk.run_krec(self.sid, 1, self.out, None, attempt=1, **kw)
            m2 = rk.run_krec(self.sid, 1, self.out, None, attempt=2, **kw)
            m3 = rk.run_krec(self.sid, 1, self.out, None, attempt=3, cf_force=third_cf,
                             cf_force_note="retry at cf%d: two playbacks errored" % third_cf, **kw)
        self.assertEqual((m1["status"], m2["status"]), ("error", "error"))
        return m3, L

    def rmgr_cfs(self):
        return sorted({"cf1" if "-cf1-" in f else "cf2" for f in os.listdir(self.sess_dir()) if f.endswith(".rmgr")})

    def test_third_attempt_that_completes_with_nothing_keeps_the_errored_matches(self):
        m3, L = self.run_three(["err2", "err2", "empty"], {2: ["good"], 1: ["good"]})
        self.assertEqual([c["cf"] for c in L.calls], [2, 2, 1])
        self.assertEqual((m3["status"], m3["cf"], m3["match_count"]), ("error", 2, 2))
        self.assertEqual(self.rmgr_cfs(), ["cf2"])
        self.assertEqual(len([f for f in os.listdir(self.sess_dir()) if f.endswith(".rmgr")]), 2)
        self.assertEqual(m3["cf_check"]["kept_cf"], 2)
        sc = json.load(open(os.path.join(self.sess_dir(), "sidecar.json"), encoding="utf-8"))
        self.assertEqual((sc["cf_retry"]["first"]["status"], sc["cf_retry"]["first"]["good"]), ("error", 2))
        self.assertEqual((sc["cf_retry"]["second"]["status"], sc["cf_retry"]["second"]["matches"]), ("completed", 0))
        kj = json.load(open(os.path.join(self.sess_dir(), "krec.json"), encoding="utf-8"))
        self.assertEqual(kj["session"]["completion"], "error")
        self.assertEqual(len(kj["matches"]), 2)
        self.assertEqual(json.load(open(os.path.join(self.sess_dir(), "manifest.json")))["status"], "error")
        self.assertEqual([f for f in os.listdir(self.sess_dir()) if f.startswith("work-cfalt")], [])

    def test_third_attempt_that_errors_too_keeps_the_first_files_and_records_both(self):
        for third_good in (["far"], ["good"]):          # even with more good matches an error never replaces
            shutil.rmtree(self.out)
            os.makedirs(self.out)
            m3, L = self.run_three(["err2", "err2", "err2"], {2: ["far"], 1: third_good})
            self.assertEqual((m3["status"], m3["cf"]), ("error", 2))
            self.assertEqual(self.rmgr_cfs(), ["cf2"])
            sc = json.load(open(os.path.join(self.sess_dir(), "sidecar.json"), encoding="utf-8"))
            self.assertEqual(sc["cf_check"]["kept_cf"], 2)
            self.assertEqual(sc["cf_retry"]["second"]["status"], "error")
            self.assertEqual(sc["cf_retry"]["second"]["cf"], 1)
            self.assertEqual(len(sc["cf_retry"]["second"]["per_match"]), 2)

    def test_third_attempt_with_strictly_more_good_matches_replaces_the_errored_pass(self):
        m3, L = self.run_three(["err2", "err2", "ok"], {2: ["far"], 1: ["good"]})
        self.assertEqual((m3["status"], m3["cf"], m3["cf_check"]["kept_cf"]), ("completed", 1, 1))
        self.assertEqual(self.rmgr_cfs(), ["cf1"])
        self.assertEqual(json.load(open(os.path.join(self.sess_dir(), "krec.json")))["session"]["completion"],
                         "completed")

    def test_third_attempt_with_no_earlier_files_just_plays(self):
        L = self.KindLauncher(["ok"])
        with mock.patch.object(verdict, "classify_match", self.fake_classify({1: ["good"]})):
            m = rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=self.source, keep_krec=False,
                            cf_retry=True, cf_force=1, cf_force_note="n", attempt=3)
        self.assertEqual((m["status"], m["cf"]), ("completed", 1))
        self.assertEqual(m["cf_check"]["state"], "replayed")

    def test_batch_third_attempt_end_to_end_keeps_the_errored_matches(self):
        L = self.KindLauncher(["err2", "err2", "empty"])
        b = rb.Batch([self.sid], self.out, 1, sleep=lambda s: None, sources={self.sid: self.source},
                     keep_krec=False, cf_retry=True,
                     runner=lambda sid, slot, out, t, **kw: rk.run_krec(sid, slot, out, t, launcher=L, **kw))
        with mock.patch.object(verdict, "classify_match", self.fake_classify({2: ["good"], 1: ["good"]})):
            b.run()
        rec = rb.load_state(b.state_path)[self.sid]
        self.assertEqual((rec["status"], rec["attempts"], rec["match_count"], rec["cf"]), ("error", 3, 2, 2))
        self.assertEqual(rec["cf_check"]["kept_cf"], 2)
        self.assertEqual(self.rmgr_cfs(), ["cf2"])

    def test_yield_request_on_the_first_pass_does_not_start_the_second(self):
        L = self.KindLauncher(["yield10", "ok"])
        with mock.patch.object(verdict, "classify_match", self.fake_classify({2: ["far"], 1: ["good"]})):
            man = rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=self.source, keep_krec=False,
                              cf_retry=True)
        self.assertEqual([c["cf"] for c in L.calls], [2])
        self.assertEqual(man["status"], "infra_error")
        self.assertIn("yield", man["error"])
        self.assertTrue(os.path.exists(os.path.join(self.sess_dir(), rk.PENDING)))
        # resumed later (the yield is over): the second pass runs even though the pending manifest says rc 10
        L2 = self.KindLauncher(["ok"])
        with mock.patch.object(verdict, "classify_match", self.fake_classify({2: ["far"], 1: ["good"]})):
            m2 = rk.run_krec(self.sid, 1, self.out, None, launcher=L2, source=self.source, keep_krec=False,
                             cf_retry=True)
        self.assertEqual(([c["cf"] for c in L2.calls], m2["status"], m2["cf"]), ([1], "completed", 1))

    def test_a_kept_yield_is_not_a_new_yield_after_the_restart_and_the_rest_of_the_queue_runs(self):
        sid2 = "64f9b0ef0102-bbbbbb"
        sources = {self.sid: self.source, sid2: self.source}
        good = {2: ["far"], 1: ["good"]}

        def batch(L):
            return rb.Batch([self.sid, sid2], self.out, 1, sleep=lambda s: None, sources=sources, keep_krec=False,
                            cf_retry=True,
                            runner=lambda sid, slot, out, t, **kw: rk.run_krec(sid, slot, out, t, launcher=L, **kw))
        b1 = batch(self.KindLauncher(["yield10"]))
        with mock.patch.object(verdict, "classify_match", self.fake_classify(good)):
            r1 = b1.run()
        self.assertEqual(r1["remaining"], 2)
        self.assertIn("yield", r1["stopped"])
        L2 = self.KindLauncher(["ok", "ok", "ok"])
        b2 = batch(L2)
        with mock.patch.object(verdict, "classify_match", self.fake_classify(good)):
            r2 = b2.run()
        self.assertEqual((r2["remaining"], r2["stopped"]), (0, None))
        st = rb.load_state(b2.state_path)
        self.assertEqual((st[self.sid]["status"], st[sid2]["status"]), ("completed", "completed"))

    def test_a_completed_pass_replaces_an_errored_one_that_recorded_no_matches(self):
        m3, L = self.run_three(["timeout", "timeout", "ok"], {2: ["far"], 1: ["far"]})
        self.assertEqual((m3["status"], m3["cf"], m3["match_count"]), ("completed", 1, 2))
        self.assertEqual(self.rmgr_cfs(), ["cf1"])

    def test_a_completed_pass_never_replaces_existing_matches_without_more_good_ones(self):
        m3, L = self.run_three(["err2", "err2", "ok"], {2: ["far"], 1: ["far"]})
        self.assertEqual((m3["status"], m3["cf"]), ("error", 2))
        self.assertEqual(self.rmgr_cfs(), ["cf2"])
        # skipped matches in the first pass are matches too
        shutil.rmtree(self.out)
        os.makedirs(self.out)
        m3, L = self.run_three(["err2", "err2", "ok"], {2: ["skipped"], 1: ["good"]})
        self.assertEqual(m3["cf"], 1)                 # strictly more good ones: replaced

    def test_better_when_the_first_pass_recorded_nothing(self):
        none_ok = rk.outcome_of([], "completed")
        none_err = rk.outcome_of([], "error")
        doubt = rk.outcome_of([{"category": "doubtful"}] * 2, "completed")
        self.assertTrue(rk.better(none_ok, doubt))
        self.assertTrue(rk.better(none_err, doubt))
        self.assertFalse(rk.better(doubt, rk.outcome_of([{"category": "doubtful"}] * 3, "completed")))
        self.assertFalse(rk.better(none_ok, rk.outcome_of([], "completed")))
        self.assertFalse(rk.better(none_ok, rk.outcome_of([{"category": "doubtful"}], "error")))

    def test_pending_is_deleted_before_the_swap(self):
        seen = []
        real = rk._swap_in

        def spy(stage, sess):
            seen.append(os.path.exists(os.path.join(sess, rk.PENDING)))
            return real(stage, sess)
        self.run_retry(good_at={2: ["far"], 1: ["good"]}, outcomes=("ok", "infra"))
        self.assertTrue(os.path.exists(os.path.join(self.sess_dir(), rk.PENDING)))
        with mock.patch.object(rk, "_swap_in", spy), \
                mock.patch.object(verdict, "classify_match", self.fake_classify({2: ["far"], 1: ["good"]})):
            rk.run_krec(self.sid, 1, self.out, None, launcher=self.TwoMatchLauncher(["ok"]), source=self.source,
                        keep_krec=False, cf_retry=True)
        self.assertEqual(seen, [False])
        self.assertFalse(os.path.exists(os.path.join(self.sess_dir(), rk.PENDING)))

    def test_disk_full_outside_the_playback_is_infrastructure(self):
        import errno
        full = OSError(errno.ENOSPC, "No space left on device")
        # the record of the counter factor check (after the second pass)
        with mock.patch.object(rk, "_record_check", side_effect=full):
            man, L = self.run_retry(good_at={2: ["far"], 1: ["good"]})
        self.assertEqual(man["status"], "infra_error")
        self.assertIn("disk full", man["error"])
        # the pending note (stop request between the passes)
        shutil.rmtree(self.out)
        os.makedirs(self.out)
        real = rk._write_json

        def fail_pending(path, obj):
            if path.endswith(rk.PENDING):
                raise full
            return real(path, obj)
        L = self.TwoMatchLauncher(["ok"])
        with mock.patch.object(rk, "_write_json", fail_pending), \
                mock.patch.object(verdict, "classify_match", self.fake_classify({2: ["far"], 1: ["good"]})):
            man = rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=self.source, keep_krec=False,
                              cf_retry=True, should_stop=lambda: bool(L.calls))
        self.assertEqual(man["status"], "infra_error")
        # the very first log line of a playback
        shutil.rmtree(self.out)
        os.makedirs(self.out)
        with mock.patch.object(rk.Log, "__call__", side_effect=full):
            man = rk.run_krec(self.sid, 1, self.out, None, launcher=tr.StubLauncher(["ok"]), source=self.source,
                              keep_krec=False)
        self.assertEqual(man["status"], "infra_error")
        self.assertIn("disk full", man["error"])

    def test_cut_session_names_from_later_drops_and_the_original_layout(self):
        recs = list(self.recs[:300]) + [inp(block())] + list(self.recs[300:310]) + [drop("Zed", 2)]
        raw = make_pj64k(recs, stamp=0x5F367BA7)
        path = os.path.join(self.src, "5f367ba70202.krec")
        with open(path, "wb") as f:
            f.write(raw)
        import convert
        _c, info = convert.cut_krec(raw)
        self.assertEqual((info["original_layout"], info["kept_later_drops"]), ("KRC1", 1))
        src = {"path": path, "sha256": sha_of(raw), "file": "5f367ba70202.krec", "cut": info}
        man = rk.run_krec("5f367ba70202", 1, self.out, None, launcher=tr.StubLauncher(["ok"]), source=src,
                          keep_krec=False)
        self.assertEqual(man["status"], "completed", man)
        kj = json.load(open(os.path.join(self.out, "5f367ba70202", "krec.json"), encoding="utf-8"))
        self.assertIn("Zed", [str(v) for v in kj["session"]["players"]["names_from_drops"].values()])
        self.assertEqual(kj["session"]["source"]["layout"], "KRC1")
        sc = json.load(open(os.path.join(self.out, "5f367ba70202", "sidecar.json"), encoding="utf-8"))
        self.assertEqual(sc["source"]["layout"], "KRC1")

    def test_cut_session_is_cut_and_marked(self):
        import struct
        recs = list(self.recs[:300]) + [inp(block())] + list(self.recs[300:320])      # one 24 byte record
        data = make_krc0(self.recs[:10], players=2, local=1, stamp=STAMP)           # (KRC0 cannot be cut)
        raw = make_raw(recs, players=2, local=1, stamp=0x5F367BA7)
        path = os.path.join(self.src, "5f367ba70101.krec")
        with open(path, "wb") as f:
            f.write(raw)
        import convert
        c, info = convert.cut_krec(raw)
        self.assertEqual(info["kept_frames"], sum(1 for t, r in self.recs[:300] if t == 1 and r))
        self.assertEqual((info["wrong_size"], info["expected_size"]), (24, 48))
        src = {"path": path, "sha256": sha_of(raw), "file": "5f367ba70101.krec", "cut": info}
        L = tr.StubLauncher(["ok"])
        man = rk.run_krec("5f367ba70101", 1, self.out, None, launcher=L, source=src, keep_krec=False)
        self.assertEqual(man["status"], "completed", man)
        self.assertEqual(man["frames"], info["kept_frames"] + sum(1 for t, r in self.recs[:300] if t == 1 and not r))
        d = os.path.join(self.out, "5f367ba70101")
        sc = json.load(open(os.path.join(d, "sidecar.json"), encoding="utf-8"))
        self.assertEqual(sc["cut"]["kept_frames"], info["kept_frames"])
        self.assertIn("shorter blocks", sc["cut"]["reason"])
        self.assertEqual(sc["source"]["sha256"], sha_of(raw))                  # of the file, not the cut data
        kj = json.load(open(os.path.join(d, "krec.json"), encoding="utf-8"))
        self.assertEqual(kj["session"]["cut"]["at_record"], info["at_record"])

    def test_no_retry_when_the_first_pass_looks_fine_or_cf_is_settled_or_off(self):
        man, L = self.run_retry(good_at={2})
        self.assertEqual([c["cf"] for c in L.calls], [2])
        self.assertNotIn("cf_retry", man)
        man, L = self.run_retry(good_at=set(), cf_table={self.sid: 2})          # mupen settled it
        self.assertEqual(len(L.calls), 1)
        man, L = self.run_retry(good_at=set(), cf_retry=False)
        self.assertEqual(len(L.calls), 1)

    def test_retry_applies_to_a_hint_too(self):
        recs = list(self.recs)
        recs.insert(0, chat("甲[CF2]", "hello"))
        data = make_krc0(recs, players=2, local=1, stamp=STAMP)
        with open(self.path, "wb") as f:
            f.write(data)
        import hashlib
        src = dict(self.source, sha256=hashlib.sha256(data).hexdigest())
        L = self.TwoMatchLauncher(["ok", "ok"])
        with mock.patch.object(verdict, "classify_match", self.fake_classify({1})):
            man = rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=src, keep_krec=False, cf_retry=True)
        self.assertEqual([c["cf"] for c in L.calls], [2, 1])
        self.assertIn("nick/chat hint", man["cf_retry"]["first"]["cf_source"])

    def test_cf_first_two_ignores_a_cf1_hint_but_not_the_mupen_table(self):
        recs = [chat("甲[CF1]", "hi")] + list(self.recs)
        data = make_krc0(recs, players=2, local=1, stamp=STAMP)
        with open(self.path, "wb") as f:
            f.write(data)
        import hashlib
        src = dict(self.source, sha256=hashlib.sha256(data).hexdigest())
        L = tr.StubLauncher(["ok"])
        man = rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=src, keep_krec=False, cf_first="two")
        self.assertEqual(L.calls[0]["cf"], 2)
        self.assertIn("hint ignored", man["cf_source"])
        L = tr.StubLauncher(["ok"])
        rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=src, keep_krec=False)      # default: the hint
        self.assertEqual(L.calls[0]["cf"], 1)
        L = tr.StubLauncher(["ok"])
        rk.run_krec(self.sid, 1, self.out, None, launcher=L, source=src, keep_krec=False, cf_first="two",
                    cf_table={self.sid: 1})
        self.assertEqual(L.calls[0]["cf"], 1)

    def test_batch_state_record_carries_the_retry(self):
        calls = []

        def runner(sid, slot, out, timeout_s, **kw):
            calls.append(kw)
            os.makedirs(os.path.join(out, sid), exist_ok=True)
            return {"session": sid, "status": "completed", "elapsed_sec": 1.0, "match_count": 2,
                    "categories": {"good": 2}, "cf": 1, "cf_source": "x", "yield_rc": 0,
                    "cf_retry": {"kept_cf": 1, "reason": "r"}}
        b = rb.Batch(["a", "b"], self.out, 1, runner=runner, sleep=lambda s: None,
                     sources={"a": {"path": "/x/a.krec", "host": "h"}}, keep_krec=False, cf_retry=True)
        b.run()
        st = rb.load_state(b.state_path)
        self.assertEqual(st["a"]["cf_retry"]["kept_cf"], 1)
        self.assertEqual(calls[0]["source"], {"path": "/x/a.krec", "host": "h"})
        self.assertFalse(calls[0]["keep_krec"])
        self.assertTrue(calls[0]["cf_retry"])
        self.assertNotIn("source", calls[1])
        self.assertNotIn("keep_tape", calls[0])


def play_rows(*spans, n=None, ports=2):
    """Rows of a tape on which `ports` ports change their input every frame inside each (first, end)
    second of spans, and hold still elsewhere."""
    n = n or max(b for _, b in spans) * 60 + 600
    rows = [[0] * 4 for _ in range(n)]
    for a, b in spans:
        for i in range(a * 60, b * 60):
            for p in range(ports):
                rows[i][p] = (i % 7) + 1
    return rows


def entry(go_s, end_s):
    return {"open_idx": go_s * 60, "go_idx": go_s * 60, "frames": (end_s - go_s) * 60, "expected_frames": None}


class CoverageTests(unittest.TestCase):
    def test_gameplay_no_match_covers_is_uncovered(self):
        rows = play_rows((20, 140), (200, 290))
        r = coverage.measure(rows, 2, [])          # a second is trimmed off each end by the 10 s window
        self.assertEqual((r["gameplay_s"], r["uncovered_s"], r["uncovered"]), (206, 206, [118, 88]))
        r = coverage.measure(rows, 2, [entry(20, 140)])
        self.assertEqual(r["uncovered"], [88])
        self.assertEqual(coverage.measure(rows, 2, [entry(20, 140), entry(200, 290)])["uncovered_s"], 0)
        # a match that stopped early still covers what the krec's estimate says it lasted
        short = dict(entry(20, 40), expected_frames=120 * 60)
        self.assertEqual(coverage.measure(rows, 2, [short])["uncovered"], [88])

    def test_a_runaway_match_covers_only_what_the_krec_says_it_lasted(self):
        rows = play_rows((20, 140), (200, 290))
        runaway = dict(entry(20, 290), expected_frames=120 * 60)
        self.assertEqual(coverage.measure(rows, 2, [runaway])["uncovered"], [88])
        slightly = dict(entry(20, 290), expected_frames=240 * 60)     # 30 s over: the recorded length stands
        self.assertEqual(coverage.measure(rows, 2, [slightly])["uncovered_s"], 0)
        unaligned = dict(runaway, go_idx=None)
        self.assertEqual(coverage.measure(rows, 2, [unaligned])["uncovered_s"], 0)

    def test_one_player_and_short_bursts_are_not_gameplay(self):
        self.assertEqual(coverage.measure(play_rows((0, 100), ports=1), 2, [])["gameplay_s"], 0)
        self.assertEqual(coverage.measure(play_rows((0, 100), ports=1), 1, [])["gameplay_s"], 0)
        self.assertEqual(coverage.measure(play_rows((10, 30), (60, 80)), 2, [])["gameplay_s"], 0)

    def test_rule(self):
        u = lambda got, total: {"gameplay_s": total, "uncovered_s": got}  # noqa: E731
        for got, total, fires in ((225, 225, True), (157, 278, True), (60, 240, True), (59, 59, False),
                                  (665, 4925, False), (155, 2734, False), (0, 0, False)):
            self.assertEqual(rk.unplayed_suspect(u(got, total))[0], fires, (got, total))
        none = rk.cf_assess([], cf=2, unplayed=u(225, 225))
        self.assertEqual(none["state"], "replay")
        self.assertIn("outside every recorded match", none["why"])
        self.assertEqual(rk.cf_assess([], cf=2, unplayed=u(33, 33))["state"], "not_checkable")
        self.assertEqual(rk.cf_assess([], cf=2, settled=True, unplayed=u(225, 225))["state"], "not_checkable")
        self.assertEqual(rk.cf_assess([], cf=2, retry=False, unplayed=u(225, 225))["state"], "not_checkable")
        good = [{"category": "good", "end_reason": 1, "reasons": [], "length_diff": 3}]
        self.assertEqual(rk.cf_assess(good, cf=2, unplayed=u(157, 278))["state"], "replay")
        self.assertEqual(rk.cf_assess(good, cf=2, unplayed=u(0, 278))["state"], "checked")


@unittest.skipUnless(tr.HAVE, "needs the 67a0ba010102 krec and fixture")
class PhaseTests(unittest.TestCase):
    """The tape work in short-lived subprocesses gives the same files; its failures are reported."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="phase-")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def convert(self, name, isolate, outcomes=("ok",), **kw):
        out = os.path.join(self.d, name)
        man = rk.run_krec("s", 1, out, None, launcher=tr.StubLauncher(list(outcomes)), krec_path=tr.KREC,
                          isolate=isolate, **kw)
        return man, os.path.join(out, "s")

    def load(self, d, fn):
        with open(os.path.join(d, fn), encoding="utf-8") as f:
            return json.load(f)

    def test_isolated_results_are_identical(self):
        (m1, d1), (m2, d2) = self.convert("in", False), self.convert("iso", True)
        self.assertEqual(m2["status"], "completed", m2)
        for m in (m1, m2):
            m.pop("elapsed_sec"), m.pop("play_sec")
        self.assertEqual(m1, m2)
        a, b = self.load(d1, "krec.json"), self.load(d2, "krec.json")
        for k in (a, b):
            for x in ("converted_at", "run_time_sec"):
                k["session"].pop(x)
        self.assertEqual(a, b)
        a, b = self.load(d1, "sidecar.json"), self.load(d2, "sidecar.json")
        for k in (a, b):
            k["run"].pop("play_sec")
        self.assertEqual(a, b)
        self.assertEqual(sorted(os.listdir(d1)), sorted(os.listdir(d2)))
        for fn in os.listdir(d1):
            if fn.endswith(".rmgr"):
                with open(os.path.join(d1, fn), "rb") as f, open(os.path.join(d2, fn), "rb") as g:
                    self.assertEqual(f.read(), g.read())

    def test_krec_json_carries_host_sha256_and_layout(self):
        _m, d = self.convert("f", False)
        sess_json = self.load(d, "krec.json")["session"]
        self.assertIsNone(sess_json["source_host"])
        with open(tr.KREC, "rb") as f:
            self.assertEqual(sess_json["source_sha256"], sha_of(f.read()))
        self.assertEqual(sess_json["layout"], "KRC1")
        src = {"host": "otherbox", "user": "someone", "path": "/r/x.krec", "file": "x.krec"}
        with mock.patch.object(rk, "fetch_krec", lambda s, dest, log=None: (tr.KREC, True)):
            out = os.path.join(self.d, "h")
            rk.run_krec("s", 1, out, None, launcher=tr.StubLauncher(["ok"]), source=src, keep_krec=False)
        self.assertEqual(self.load(os.path.join(out, "s"), "krec.json")["session"]["source_host"], "otherbox")

    def test_an_error_in_a_subprocess_is_reported_like_one_in_process(self):
        bad = os.path.join(self.d, "bad.krec")
        with open(bad, "wb") as f:
            f.write(b"not a krec")
        got = [rk.run_krec("s", 1, os.path.join(self.d, str(i)), None, launcher=tr.StubLauncher([]),
                           krec_path=bad, isolate=i) for i in (False, True)]
        self.assertEqual([m["status"] for m in got], ["error", "error"])
        self.assertEqual(got[0]["error"], got[1]["error"])

    def test_a_subprocess_that_dies_is_an_infrastructure_error(self):
        real = rk.subprocess.Popen

        def killed(cmd, *a, **k):
            if "--phase" in cmd:
                cmd = [sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"]
            return real(cmd, *a, **k)
        with mock.patch.object(rk.subprocess, "Popen", killed):
            man, d = self.convert("k", True, outcomes=())
        self.assertEqual(man["status"], "infra_error")
        self.assertIn("ended with status -9", man["error"])
        self.assertEqual([f for f in os.listdir(d) if f.startswith("work-")], [])

    def test_a_finish_step_that_dies_once_is_retried_with_the_playback_kept(self):
        for isolate in (False, True):
            real, calls = rk._phase, []

            def once(name, args, iso):
                calls.append(name)
                if name == "finish" and calls.count("finish") == 1:
                    args["manifest"]["half"] = True             # what a half-done step leaves behind
                    raise rk.PhaseDied("the finish subprocess ended with status -9")
                return real(name, args, iso)
            with mock.patch.object(rk, "_phase", once):
                man, d = self.convert("r%d" % isolate, isolate)
            self.assertEqual((man["status"], man["match_count"]), ("completed", 1))
            self.assertNotIn("half", man)
            self.assertEqual(calls, ["prepare", "finish", "finish"])
            with open(os.path.join(d, "run.log"), encoding="utf-8") as f:
                self.assertIn("finish step failed", f.read())

    def test_a_finish_step_that_dies_twice_is_infrastructure(self):
        real, calls = rk._phase, []

        def dies(name, args, iso):
            calls.append(name)
            if name == "finish":
                raise rk.PhaseDied("the finish subprocess ended with status -9")
            return real(name, args, iso)
        with mock.patch.object(rk, "_phase", dies):
            man, d = self.convert("t", False)
        self.assertEqual((man["status"], calls.count("finish")), ("infra_error", 2))

    def test_a_subprocess_that_hangs_is_killed_and_is_infrastructure(self):
        real, started = rk.subprocess.Popen, []

        def hang(cmd, *a, **k):
            if "--phase" in cmd:
                self.assertTrue(k.get("start_new_session"))
                p = real([sys.executable, "-c", "import time; time.sleep(600)"], *a, **k)
                started.append(p)
                return p
            return real(cmd, *a, **k)
        with mock.patch.object(rk.subprocess, "Popen", hang), mock.patch.object(rk, "PHASE_TIMEOUT_S", 1):
            man, d = self.convert("hang", True, outcomes=())
        self.assertEqual(man["status"], "infra_error")
        self.assertIn("did not finish within 1 s and was killed", man["error"])
        self.assertEqual([p.returncode for p in started], [-9])
        with open(os.path.join(d, "run.log"), encoding="utf-8") as f:
            self.assertIn("INFRASTRUCTURE: the prepare subprocess did not finish", f.read())

    def test_a_stop_request_while_waiting_for_a_permit_starts_no_playback(self):
        L = tr.StubLauncher([])
        out = os.path.join(self.d, "stop")
        man = rk.run_krec("s", 1, out, None, launcher=L, krec_path=tr.KREC, should_stop=lambda: True)
        self.assertEqual((man["status"], L.calls), ("infra_error", []))
        self.assertIn("stop requested before the playback", man["error"])
        self.assertEqual([f for f in os.listdir(os.path.join(out, "s")) if f.startswith("work-")], [])

    def test_at_most_two_tape_builds_at_once(self):
        import threading
        import time
        now, peak, lock = [0], [0], threading.Lock()

        def slow(a):
            with lock:
                now[0] += 1
                peak[0] = max(peak[0], now[0])
            time.sleep(0.05)
            with lock:
                now[0] -= 1
            return {}
        with mock.patch.dict(rk.PHASES, {"prepare": slow}):
            ts = [threading.Thread(target=rk._phase, args=("prepare", {}, False)) for _ in range(8)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(peak[0], 2)

    def test_batch_asks_for_isolation(self):
        seen = []

        def runner(sid, slot, out, timeout_s, **kw):
            seen.append(kw.get("isolate"))
            os.makedirs(os.path.join(out, sid), exist_ok=True)
            return ok_manifest(sid)
        rb.Batch(["a"], self.d, 1, runner=runner, sleep=lambda s: None, isolate=True).run()
        self.assertEqual(seen, [True])


class InvalidSettingsTests(unittest.TestCase):
    def test_impossible_settings(self):
        f = verdict.invalid_settings
        self.assertIsNone(f(None, [0, 0, 2, 2]))
        self.assertIsNone(f({"stage": 6, "characters": [9, 2, None, None]}, [0, 0, 2, 2]))
        self.assertEqual(f({"stage": 64, "characters": [0, 0, 0, 0]}, [0, 0, 0, 0]), "stage 64")
        self.assertEqual(f({"stage": 6, "characters": [9, 0x30, 0, 0]}, [0, 0, 2, 2]), "character 48 in port 2")
        self.assertIsNone(f({"stage": 6, "characters": [9, 2, 0x30, 0]}, [0, 0, 2, 2]))      # port 3 is empty
        self.assertIsNone(f({"stage": 16, "characters": [11, 0]}, [0, 0]))
        self.assertIn("invalid_settings", verdict.__doc__)


class DiskGuardAndOrderTests(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="dg-")

    def tearDown(self):
        shutil.rmtree(self.out, ignore_errors=True)

    def test_no_new_session_below_the_limit_and_resume_when_there_is_room(self):
        free = [0.4e9, 0.9e9, 1.4e9, 1.6e9, 5e9, 5e9, 5e9]
        started, sleeps = [], []

        def disk_free():
            return free.pop(0) if len(free) > 1 else free[0]

        def runner(sid, slot, out, timeout_s, **kw):
            started.append((sid, len(sleeps)))
            os.makedirs(os.path.join(out, sid), exist_ok=True)
            return {"session": sid, "status": "completed", "elapsed_sec": 1.0, "match_count": 0,
                    "categories": {}, "cf": 2, "yield_rc": 0}
        b = rb.Batch(["b", "a", "c"], self.out, 1, runner=runner, sleep=sleeps.append,
                     min_free_bytes=int(1.5e9), disk_free=disk_free)
        b.run()
        self.assertEqual([s for s, _ in started], ["b", "a", "c"])          # list (date) order kept
        self.assertEqual(started[0][1], 6)                                  # 3 low readings, two 30 s slices each
        log = open(os.path.join(self.out, "pj64kve-archive.log"), encoding="utf-8").read()
        self.assertEqual(log.count("DISK GUARD"), 1)
        self.assertIn("0.40 GB free", log)
        self.assertIn("free again", log)
        self.assertTrue(all(s <= 30 for s in sleeps))

    def test_stop_request_ends_the_wait(self):
        started = []
        b = rb.Batch(["a"], self.out, 1, runner=lambda *a, **k: started.append(a) or {}, sleep=lambda s: None,
                     min_free_bytes=int(1.5e9), disk_free=lambda: 1)
        threading_stop = b.request_stop
        orig = b._interruptible_sleep

        def sleeper(seconds, step=30.0):
            threading_stop("test")
            orig(seconds, step)
        b._interruptible_sleep = sleeper
        res = b.run()
        self.assertEqual(started, [])
        self.assertEqual(res["remaining"], 1)

    def test_guard_off_by_default_in_the_class_and_on_in_the_cli(self):
        b = rb.Batch(["a"], self.out, 1, runner=lambda sid, slot, out, t, **k: (
            os.makedirs(os.path.join(out, sid), exist_ok=True) or {"status": "completed", "match_count": 0,
                                                                   "categories": {}}), sleep=lambda s: None,
                     disk_free=lambda: 0)
        self.assertEqual(b.min_free_bytes, 0)
        b.run()
        self.assertEqual(len(rb.load_state(b.state_path)), 1)
        import io
        with mock.patch.object(rb, "Batch") as B, mock.patch.object(rb.rk, "sync_tools"), \
                mock.patch.object(rb, "lock_out_dir", return_value=io.StringIO()):
            B.return_value.run.return_value = {}
            lst = os.path.join(self.out, "l.json")
            json.dump({"sessions": [{"id": "a", "source": {"path": "/x"}}]}, open(lst, "w"))
            rb.main(["--sessions", lst, "--out", self.out, "--slots", "1", "--no-board", "--no-sync",
                     "--no-keep-krec"])
            kw = B.call_args.kwargs
            self.assertEqual(kw["min_free_bytes"], int(1.5e9))
            self.assertFalse(kw["keep_krec"])
            self.assertFalse(kw["keep_tape"])
            self.assertTrue(kw["cf_retry"])
            self.assertEqual(kw["sources"]["a"]["path"], "/x")


def ok_manifest(sid, **kw):
    return dict({"session": sid, "status": "completed", "elapsed_sec": 1.0, "match_count": 0, "categories": {},
                 "cf": 2, "yield_rc": 0}, **kw)


class BatchRobustnessTests(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="rob-")

    def tearDown(self):
        shutil.rmtree(self.out, ignore_errors=True)

    def mk(self, ids, runner, **kw):
        kw.setdefault("sleep", lambda s: None)
        return rb.Batch(ids, self.out, kw.pop("slots", 1), runner=runner, **kw)

    def test_two_errors_then_one_try_at_the_other_cf(self):
        calls = []

        def runner(sid, slot, out, timeout_s, **kw):
            calls.append((kw["attempt"], kw.get("cf_force")))
            os.makedirs(os.path.join(out, sid), exist_ok=True)
            if kw.get("cf_force"):
                return ok_manifest(sid, cf=kw["cf_force"], cf_check={"state": "replayed", "why": kw["cf_force_note"],
                                                                      "kept_cf": kw["cf_force"]})
            return ok_manifest(sid, status="error", error="stalled", cf=2)
        b = self.mk(["a"], runner, cf_retry=True)
        b.run()
        self.assertEqual(calls, [(1, None), (2, None), (3, 1)])
        rec = rb.load_state(b.state_path)["a"]
        self.assertEqual((rec["status"], rec["cf"], rec["attempts"]), ("completed", 1, 3))
        self.assertEqual(rec["cf_check"]["state"], "replayed")
        self.assertIn("two playbacks at cf2", rec["cf_check"]["why"])

    def test_the_other_cf_is_not_tried_when_off_settled_or_stopped_or_no_alternative(self):
        for kw, cf in (({"cf_retry": False}, 2), ({"cf_retry": True, "cf_table": {"a": 2}}, 2),
                       ({"cf_retry": True}, 3)):
            calls = []

            def runner(sid, slot, out, timeout_s, **k):
                calls.append(k["attempt"])
                os.makedirs(os.path.join(out, sid), exist_ok=True)
                return ok_manifest(sid, status="error", error="stalled", cf=cf)
            shutil.rmtree(self.out)
            os.makedirs(self.out)
            b = self.mk(["a"], runner, **kw)
            b.run()
            self.assertEqual(calls, [1, 2], kw)
            self.assertEqual(rb.load_state(b.state_path)["a"]["status"], "error")

    def test_a_third_attempt_that_errors_too_is_an_error_with_both_recorded(self):
        def runner(sid, slot, out, timeout_s, **kw):
            os.makedirs(os.path.join(out, sid), exist_ok=True)
            return ok_manifest(sid, status="error", error="stalled", cf=kw.get("cf_force") or 2)
        b = self.mk(["a"], runner, cf_retry=True)
        b.run()
        rec = rb.load_state(b.state_path)["a"]
        self.assertEqual(rec["status"], "error")
        self.assertEqual(rec["attempts"], 3)
        self.assertIn("errored too", rec["cf_check"]["why"])

    def test_disk_full_raised_outside_the_runner_is_infrastructure_not_error(self):
        import errno

        def runner(sid, slot, out, timeout_s, **kw):
            raise OSError(errno.ENOSPC, "No space left on device")
        b = self.mk(["a"], runner, infra_max=2)
        b.run()
        rec = rb.load_state(b.state_path)["a"]
        self.assertEqual(rec["status"], "infra_error")
        self.assertIn("disk full", rec["error"])

        def other(sid, slot, out, timeout_s, **kw):
            raise ValueError("bug")
        shutil.rmtree(self.out)
        b = self.mk(["a"], other)
        b.run()
        self.assertEqual(rb.load_state(b.state_path)["a"]["status"], "error")

    def test_a_failed_repair_and_a_torn_line_do_not_lose_the_next_state_line(self):
        import errno
        path = os.path.join(self.out, "state.jsonl")
        with open(path, "w") as f:
            f.write(json.dumps({"session": "old", "status": "completed"}) + "\n" + '{"session": "torn", "sta')
        real_open, fails = open, [1]

        def flaky(p, *a, **k):
            if str(p).endswith("state.jsonl") and "a" in (a[0] if a else k.get("mode", "")) and fails[0]:
                fails[0] -= 1
                with real_open(p, "ab") as f:                 # half a line reached the disk
                    f.write(b'{"session": "x", "st')
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_open(p, *a, **k)
        b = self.mk([], lambda *a, **k: None)
        with mock.patch("builtins.open", flaky), \
                mock.patch.object(rb, "repair_state", side_effect=OSError(errno.ENOSPC, "full")):
            self.assertTrue(b.append_state({"session": "new", "status": "completed"}))
        got = rb.load_state(path)
        self.assertEqual(sorted(got), ["new", "old"])
        self.assertIn("state repair failed", open(os.path.join(self.out, "pj64kve-archive.log")).read())

    def test_unreachable_desktop_is_waited_for_without_using_up_the_tries(self):
        calls, probes = [], [False, False, False, True]

        def runner(sid, slot, out, timeout_s, **kw):
            calls.append(sid)
            os.makedirs(os.path.join(out, sid), exist_ok=True)
            if len(calls) == 1:
                return ok_manifest(sid, status="infra_error", error="infrastructure: ssh failed")
            return ok_manifest(sid)
        sleeps = []
        b = self.mk(["a"], runner, infra_max=2, reachable=lambda: probes.pop(0) if probes else True,
                    sleep=sleeps.append)
        res = b.run()
        self.assertEqual(calls, ["a", "a"])
        self.assertEqual(b.infra_count, {"a": 1})
        self.assertEqual(res["gave_up"], [])
        self.assertEqual(rb.load_state(b.state_path)["a"]["status"], "completed")
        log = open(os.path.join(self.out, "pj64kve-archive.log")).read()
        self.assertEqual(log.count("does not answer"), 1)
        self.assertIn("answers again", log)
        self.assertGreaterEqual(len(sleeps), 3)

    def test_a_stop_request_ends_the_wait_for_the_desktop_and_the_session_stays_remaining(self):
        def runner(sid, slot, out, timeout_s, **kw):
            os.makedirs(os.path.join(out, sid), exist_ok=True)
            return ok_manifest(sid, status="infra_error", error="infrastructure: ssh failed")
        holder = []
        b = self.mk(["a"], runner, reachable=lambda: False, sleep=lambda s: holder[0].request_stop("test"))
        holder.append(b)
        res = b.run()
        self.assertEqual((res["remaining"], res["gave_up"]), (1, []))
        self.assertEqual(b.infra_count, {})

    def test_sessions_given_up_on_are_reported_and_main_exits_non_zero(self):
        import io

        def runner(sid, slot, out, timeout_s, **kw):
            os.makedirs(os.path.join(out, sid), exist_ok=True)
            return ok_manifest(sid, status="infra_error", error="infrastructure: x") if sid == "a" else ok_manifest(sid)
        b = self.mk(["a", "b"], runner, infra_max=3, reachable=lambda: True)
        res = b.run()
        self.assertEqual((res["remaining"], res["gave_up"], res["gave_up_count"]), (0, ["a"], 1))
        self.assertIn("GAVE UP on 1 sessions", open(os.path.join(self.out, "pj64kve-archive.log")).read())
        lst = os.path.join(self.out, "l.json")
        json.dump(["a"], open(lst, "w"))
        with mock.patch.object(rb, "Batch") as B, mock.patch.object(rb.rk, "sync_tools"), \
                mock.patch.object(rb, "lock_out_dir", return_value=io.StringIO()), \
                mock.patch.object(rb, "other_runs", return_value=[]):
            B.return_value.run.return_value = res
            self.assertEqual(rb.main(["--sessions", lst, "--out", self.out, "--slots", "1", "--no-sync"]), 6)
            B.return_value.run.return_value = {"remaining": 0, "stopped": None, "gave_up": []}
            self.assertEqual(rb.main(["--sessions", lst, "--out", self.out, "--slots", "1", "--no-sync"]), 0)

    def test_start_check_finds_run_batch_behind_any_python_flags_and_leftover_lease_clients(self):
        proc = tempfile.mkdtemp(prefix="proc-")
        try:
            procs = {
                "201": ["/usr/bin/python3", "-X", "dev", "-W", "ignore", "-u", "/x/run_batch.py", "--out", "/y"],
                "202": ["/usr/bin/nice", "-n", "19", "python3.12", "-B", "run_batch.py"],
                "203": ["python3", "-c", "import run_batch  # run_batch.py"],
                "204": ["python3", "-m", "pytest", "run_batch.py"],
                "205": ["/opt/bin/lease", "run", "--host", "otherbox", "--class", "tests",
                        "--", "/usr/bin/nice", "-n", "19", "/srv/pj64kve/slot/run_one.sh", "slot1"],
                "206": ["/opt/bin/lease", "run", "--host", "x", "--", "sleep", "9"],
                "207": ["grep", "run_batch.py"],
            }
            for pid, args in procs.items():
                os.makedirs(os.path.join(proc, pid))
                with open(os.path.join(proc, pid, "cmdline"), "wb") as f:
                    f.write(b"\0".join(a.encode() for a in args) + b"\0")

            class R:
                returncode, stdout, stderr = 1, "", ""
            self.addCleanup(setattr, rk, "LEASE_COMMAND", rk.LEASE_COMMAND)
            rk.LEASE_COMMAND = "/opt/bin/lease run"
            msgs = rb.other_runs(ssh=lambda *c: R(), proc_dir=proc)
            self.assertEqual(sorted(m.split("pid ")[1].split(":")[0] for m in msgs), ["201", "202", "205"])
            self.assertIn("lease client", [m for m in msgs if "pid 205" in m][0])
            # a batch never counts itself, whatever its command line
            os.makedirs(os.path.join(proc, str(os.getpid())))
            with open(os.path.join(proc, str(os.getpid()), "cmdline"), "wb") as f:
                f.write(b"python3\0run_batch.py\0")
            self.assertEqual(len(rb.other_runs(ssh=lambda *c: R(), proc_dir=proc)), 3)
        finally:
            shutil.rmtree(proc)

    def test_start_check_skips_the_processes_own_ancestors(self):
        proc = tempfile.mkdtemp(prefix="proc-")
        try:
            me = os.getpid()
            tree = {me: (["python3", "run_batch.py"], 3001), 3001: (["timeout", "9h", "python3", "run_batch.py"], 3002),
                    3002: (["python3", "-u", "/x/run_batch.py"], 1), 3003: (["python3", "run_batch.py"], 1)}
            for pid, (args, ppid) in tree.items():
                os.makedirs(os.path.join(proc, str(pid)))
                with open(os.path.join(proc, str(pid), "cmdline"), "wb") as f:
                    f.write(b"\0".join(a.encode() for a in args) + b"\0")
                with open(os.path.join(proc, str(pid), "stat"), "w") as f:
                    f.write("%d (python3 x) S %d 1 1 0\n" % (pid, ppid))

            class R:
                returncode, stdout, stderr = 1, "", ""
            msgs = rb.other_runs(ssh=lambda *c: R(), proc_dir=proc)
            self.assertEqual([m.split("pid ")[1].split(":")[0] for m in msgs], ["3003"])
        finally:
            shutil.rmtree(proc)

    def test_unreachable_desktop_logs_a_reminder_every_30_minutes_with_the_last_error(self):
        t = [0.0]
        holder = []

        def sleep(d):
            t[0] += d
            if t[0] > 4 * 3600:
                holder[0].request_stop("test")

        def runner(sid, slot, out, timeout_s, **kw):
            os.makedirs(os.path.join(out, sid), exist_ok=True)
            return ok_manifest(sid, status="infra_error", error="infrastructure: ssh failed")

        def down():
            raise OSError("ssh rc 255: no route to host")
        b = rb.Batch(["a"], self.out, 1, runner=runner, reachable=down, sleep=sleep, clock=lambda: t[0])
        holder.append(b)
        b.run()
        log = open(os.path.join(self.out, "pj64kve-archive.log")).read()
        self.assertIn("does not answer (ssh rc 255: no route to host)", log)
        self.assertGreaterEqual(log.count("still unreachable after"), 6)
        self.assertRegex(log, r"still unreachable after (30|31|32|33|34|35) min \(ssh rc 255: no route to host\)")

    def test_state_write_failure_is_waited_out_and_retried(self):
        import errno
        real_open, fails = open, [2]

        def flaky(path, *a, **k):
            if str(path).endswith("state.jsonl") and "a" in (a[0] if a else k.get("mode", "")) and fails[0]:
                fails[0] -= 1
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_open(path, *a, **k)
        sleeps = []

        def runner(sid, slot, out, timeout_s, **kw):
            os.makedirs(os.path.join(out, sid), exist_ok=True)
            return ok_manifest(sid)
        b = rb.Batch(["a", "b"], self.out, 1, runner=runner, sleep=sleeps.append)
        with mock.patch("builtins.open", flaky):
            b.run()
        self.assertEqual(sorted(rb.load_state(b.state_path)), ["a", "b"])
        log = open(os.path.join(self.out, "pj64kve-archive.log"), encoding="utf-8").read()
        self.assertEqual(log.count("state write failed"), 2)
        self.assertEqual(len(sleeps), 4)             # two 30 s slices per failed write (60 s wait)

    def test_a_dying_worker_loop_is_resumed_and_run_never_returns_early(self):
        calls = []
        b = self.mk(["a", "b", "c"], lambda sid, slot, out, t, **k: (
            calls.append(sid), os.makedirs(os.path.join(out, sid), exist_ok=True), ok_manifest(sid))[2])
        orig, boom = b.allowed_workers, [1]

        def allowed():
            if boom[0]:
                boom[0] -= 1
                raise ValueError("boom")
            return orig()
        b.allowed_workers = allowed
        b.run()
        self.assertEqual(calls, ["a", "b", "c"])
        self.assertIn("worker 1: unexpected ValueError", open(os.path.join(self.out, "pj64kve-archive.log")).read())

    def test_workers_that_end_without_a_stop_are_restarted_then_run_raises(self):
        b = self.mk(["a", "b"], lambda *a, **k: ok_manifest("x"))
        b.worker = lambda slot: None                 # dies at once, leaving the queue
        with self.assertRaisesRegex(RuntimeError, "keep ending with 2 sessions left"):
            b.run()
        log = open(os.path.join(self.out, "pj64kve-archive.log")).read()
        self.assertEqual(log.count("all workers ended"), rb.MAX_WORKER_RESTARTS + 1)
        self.assertEqual(rb.main.__module__, "run_batch")

    def test_main_returns_5_when_run_raises(self):
        import io
        lst = os.path.join(self.out, "l.json")
        json.dump(["a"], open(lst, "w"))
        with mock.patch.object(rb, "Batch") as B, mock.patch.object(rb.rk, "sync_tools"), \
                mock.patch.object(rb, "lock_out_dir", return_value=io.StringIO()), \
                mock.patch.object(rb, "other_runs", return_value=[]):
            B.return_value.run.side_effect = RuntimeError("workers keep ending")
            self.assertEqual(rb.main(["--sessions", lst, "--out", self.out, "--slots", "1", "--no-sync"]), 5)

    def test_disk_guard_reminds_every_30_minutes_and_posts_to_the_board_once(self):
        t = [0.0]
        free = [0.5e9] * 8 + [5e9]
        sleeps = []

        def sleep(s):
            sleeps.append(s)
            t[0] += s * 25                          # 30 s slices pass as 12.5 minutes of wall time

        class Board:
            posts = []

            def post_status(self, text):
                self.posts.append(text)

            def release_requested(self):
                return False

            def priority_active(self):
                return False

            def claim(self, *a, **k):
                return "c1"

            def renew(self, *a, **k):
                pass

            def free(self, *a, **k):
                pass
        board = Board()
        b = rb.Batch(["a"], self.out, 1, board=board, sleep=sleep, clock=lambda: t[0],
                     runner=lambda sid, slot, out, tt, **k: (os.makedirs(os.path.join(out, sid), exist_ok=True),
                                                             ok_manifest(sid))[1],
                     min_free_bytes=int(1.5e9), disk_free=lambda: free.pop(0) if len(free) > 1 else free[0])
        b.run()
        log = open(os.path.join(self.out, "pj64kve-archive.log"), encoding="utf-8").read()
        self.assertEqual(log.count("DISK GUARD: only"), 1)
        self.assertGreaterEqual(log.count("DISK GUARD still blocking"), 2)
        self.assertIn("still blocking after 50 min", log)
        self.assertEqual(len(board.posts), 1)
        self.assertIn("DISK GUARD", board.posts[0])
        self.assertEqual(rb.load_state(b.state_path)["a"]["status"], "completed")

    def test_other_runs_are_refused(self):
        proc = tempfile.mkdtemp(prefix="proc-")
        try:
            for pid, args in (("101", ["/usr/bin/python3", "-I", "/x/Tools/pj64kve/run_batch.py", "--out", "/y"]),
                              ("102", ["/usr/bin/python3", "/z/other.py"]),
                              ("103", ["vim", "run_batch.py"])):
                os.makedirs(os.path.join(proc, pid))
                with open(os.path.join(proc, pid, "cmdline"), "wb") as f:
                    f.write(b"\0".join(a.encode() for a in args) + b"\0")

            class R:
                def __init__(self, rc, out="", err=""):
                    self.returncode, self.stdout, self.stderr = rc, out, err
            clear = rb.other_runs(ssh=lambda *c: R(1), proc_dir=proc, host="")
            self.assertEqual(len(clear), 1)
            self.assertIn("pid 101", clear[0])
            shutil.rmtree(os.path.join(proc, "101"))
            self.assertEqual(rb.other_runs(ssh=lambda *c: R(1), proc_dir=proc, host=""), [])
            m = rb.other_runs(ssh=lambda *c: R(0, "4242 /bin/bash /srv/pj64kve/src/pj64kve/slot/run_one.sh slot1\n"),
                              proc_dir=proc, host="")
            self.assertIn("run_one.sh is running on this machine", m[0])
            self.assertIn("could not check", rb.other_runs(ssh=lambda *c: R(255, "", "ssh: no route"), proc_dir=proc, host="")[0])

            def boom(*c):
                raise OSError("ssh missing")
            self.assertIn("could not check", rb.other_runs(ssh=boom, proc_dir=proc, host="")[0])
        finally:
            shutil.rmtree(proc)

    def test_main_refuses_before_syncing(self):
        lst = os.path.join(self.out, "l.json")
        json.dump(["a"], open(lst, "w"))
        with mock.patch.object(rb.rk, "sync_tools") as sync, mock.patch.object(rb, "Batch") as B, \
                mock.patch.object(rb, "other_runs", return_value=["another run_batch.py is running here (pid 1)"]):
            rc = rb.main(["--sessions", lst, "--out", self.out, "--slots", "1"])
        self.assertEqual(rc, 4)
        sync.assert_not_called()
        B.assert_not_called()


class CutTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="cut-")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_sessions_with_short_records_are_cut_when_much_is_left(self):
        good = [inp(block(), block())] * (sl.MIN_CUT_FRAMES + 5)
        short = [inp(block())] * 3 + [inp(block(), block())] * 4
        big = make_pj64k(good + short, stamp=0x60000001)
        small = make_pj64k([inp(block(), block())] * 50 + short, stamp=0x60000002)
        for name, data in (("60000001" "0102.krec", big), ("60000002" "0102.krec", small)):
            with open(os.path.join(self.d, name), "wb") as f:
                f.write(data)
        sessions, excluded = sl.scan(self.d)
        self.assertEqual([e["id"] for e in sessions], ["600000010102"])
        e = sessions[0]
        self.assertEqual(e["frames"], sl.MIN_CUT_FRAMES + 5)
        self.assertEqual(e["cut"]["kept_frames"], sl.MIN_CUT_FRAMES + 5)
        self.assertEqual((e["cut"]["wrong_size"], e["cut"]["expected_size"]), (24, 48))
        self.assertIn("unreadable: input record of 24 bytes for 2 players (only 50 good frames", excluded[0]["reason"])
        out = sl.merge([{"sessions": sessions, "excluded": excluded}])
        self.assertEqual(out["totals"]["cut"], 1)
        p = os.path.join(self.d, "s.json")
        json.dump(out, open(p, "w"))
        ids, sources = rb.load_entries(p)
        self.assertEqual(sources[ids[0]]["cut"]["kept_frames"], sl.MIN_CUT_FRAMES + 5)

    def test_krc0_with_short_records_is_not_cut(self):
        data = make_krc0([inp(block(), block())] * 20 + [inp(block())], stamp=STAMP)
        e, why = sl.describe(data, "64F9B0EF_x.krec")
        self.assertIsNone(e)
        self.assertIn("unreadable: input record of 24 bytes for 2 players", why)


if __name__ == "__main__":
    unittest.main()
