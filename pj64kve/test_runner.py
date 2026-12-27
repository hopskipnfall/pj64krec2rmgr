"""Tests for run_krec / run_batch with every external piece stubbed (no ssh, lease tool, board or emulator).
Run: python3 -I pj64kve/test_runner.py"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run_batch as rb  # noqa: E402
import run_krec as rk  # noqa: E402
import tape as tapemod  # noqa: E402
import localconfig  # noqa: E402
sys.path.insert(0, os.path.join(HERE, "..", "pj64k-archive"))
from test_convert import block, inp, make_pj64k  # noqa: E402

# private files: <samples>/67a0ba010102.krec (subfolders are searched) and <fixtures>/67a0ba010102-4.rmgr
FIXTURES = os.environ.get("PJ64KREC_FIXTURES") or localconfig.get_path("tests", "rmgr_fixtures")
SRC = os.environ.get("PJ64KREC_SAMPLES") or localconfig.get_path("tests", "krec_samples")


def _find(root, name):
    for d, _dirs, files in os.walk(root) if root else ():
        if name in files:
            return os.path.join(d, name)
    return ""


KREC = _find(SRC, "67a0ba010102.krec")
HAVE = bool(KREC) and bool(FIXTURES) and os.path.exists(os.path.join(FIXTURES, "67a0ba010102-4.rmgr"))


class StubLauncher:
    """Plays 'successfully': the fetched dir holds one fixture match, or a TIMEOUT marker."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)     # "ok" | "timeout"
        self.calls = []

    def play(self, slot, tape_path, run_name, cf, max_seconds, log, wall_limit):
        self.calls.append(dict(slot=slot, tape=tape_path, run=run_name, cf=cf, max=max_seconds))
        kind = self.outcomes.pop(0)
        tape = tapemod.read_tape(tape_path)
        frames = sum(isinstance(e, tapemod.Values) for e in tape.events)
        d = tempfile.mkdtemp(prefix="fetch-", dir=os.path.dirname(tape_path))
        os.makedirs(os.path.join(d, "rmgr"))
        stem = os.path.basename(tape_path)[:-len(".tape")]
        if kind == "ok":
            shutil.copy(os.path.join(FIXTURES, "67a0ba010102-4.rmgr"), os.path.join(d, "rmgr", stem + "-1.rmgr"))
            open(os.path.join(d, "PJ64KVE_DONE"), "w").write("done\n")
            open(os.path.join(d, "rmgr", "RECORDER_DONE"), "w").write(
                "files=1 frames=%d aborted=0 bad_layout=0 ring_waits=0\n" % frames)
            json.dump({"emulator": {"sha256": "e" * 64}, "plugins": {"registry": {}},
                       "save_file": {"sha256_after_run": "s" * 64}, "stub_client": {}, "rom": {},
                       "wine": "wine-9.0", "host": "stub"}, open(os.path.join(d, "slot_info.json"), "w"))
            open(os.path.join(d, "yield_rc"), "w").write("0\n")
            return {"rc": 0, "text": "run_one rc=0", "fetched": d}
        if kind in ("empty", "count_mismatch", "gap"):
            open(os.path.join(d, "PJ64KVE_DONE"), "w").close()
            n = {"empty": 0, "count_mismatch": 3, "gap": 1}[kind]
            if kind != "empty":
                num = 2 if kind == "gap" else 4        # a lone file numbered 2 leaves a gap
                shutil.copy(os.path.join(FIXTURES, "67a0ba010102-4.rmgr"),
                            os.path.join(d, "rmgr", "%s-%d.rmgr" % (stem, num)))
            open(os.path.join(d, "rmgr", "RECORDER_DONE"), "w").write(
                "files=%d frames=%d aborted=0 bad_layout=0\n" % (n, frames))
            json.dump({}, open(os.path.join(d, "slot_info.json"), "w"))
            return {"rc": 0, "text": "", "fetched": d}
        if kind == "infra":
            shutil.rmtree(d)
            return {"rc": 255, "text": "ssh failed", "fetched": None, "started": False, "infra": "ssh failed"}
        open(os.path.join(d, "TIMEOUT"), "w").write("no DONE within %ds\n" % max_seconds)
        return {"rc": 3, "text": "run_one rc=3", "fetched": d}


class CheatMismatchTests(unittest.TestCase):
    def test_mismatch_column_ignores_one_shot_and_small_gaps(self):
        import tempfile
        cc = [{"address": "810A28F8", "held": 1000, "not_held": 3, "garbled": 0, "one_shot": False},
              {"address": "800A2A90", "held": 0, "not_held": 0, "garbled": 0, "one_shot": True, "one_shot_frames": 1000},
              {"address": "812162E6", "held": 10, "not_held": 990, "garbled": 0, "one_shot": False}]
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "sidecar.json")
            json.dump({"cheat_check": cc}, open(p, "w"))
            self.assertEqual(rb.cheat_mismatch(p), "812162E6:990/1000")
            self.assertEqual(rb.cheat_mismatch(os.path.join(d, "none.json")), "")
        self.assertIn("flags", rb.CSV_COLS)
        self.assertIn("cheat_mismatch", rb.CSV_COLS)


class TimeoutTests(unittest.TestCase):
    def test_formula(self):
        self.assertAlmostEqual(rk.timeout_for_frames(191708), 1.5 * 191708 / 30.0 + 300)
        self.assertAlmostEqual(rk.timeout_for_frames(0), 300)
        self.assertGreater(rk.timeout_for_frames(191708), 3600)      # the ~57 min run fits with room


class PlayTapeTests(unittest.TestCase):
    def test_trailing_drops_removed_and_all_on_retry(self):
        V = tapemod.Values(b"")
        t = tapemod.Tape(game_name=b"x", player=1, num_players=2, epoch=1, cf=2, cf_source="t",
                         names=[b""] * 4, cheats=[],
                         events=[V, tapemod.Drop(b"a", 1), V, tapemod.Chat(b"n", b"m"),
                                 tapemod.Drop(b"b", 2), tapemod.Drop(b"c", 1)])
        p1, n1 = rk.play_tape(t)
        self.assertEqual(n1, 2)
        self.assertEqual([type(e).__name__ for e in p1.events], ["Values", "Drop", "Values", "Chat"])
        p2, n2 = rk.play_tape(t, all_drops=True)
        self.assertEqual(n2, 3)
        self.assertEqual(len(t.events), 6)                       # the original is untouched
        same, n0 = rk.play_tape(p2)
        self.assertEqual(n0, 0)


class CfFileTests(unittest.TestCase):
    """slot/run_one.sh writes the run's CF into the slot's rom database (other sections untouched)."""

    def test_cf_written_per_run(self):
        slot_src = os.path.join(HERE, "slot")
        tmp = tempfile.mkdtemp(prefix="runone-")
        try:
            scripts = os.path.join(tmp, "scripts")
            os.makedirs(scripts)
            for f in ("run_one.sh", "set_cf.py", "code_table.py"):
                shutil.copy(os.path.join(slot_src, f), scripts)
            shutil.copy(os.path.join(HERE, "roms.py"), tmp)           # set_cf.py imports it from one level up
            # fake collaborators: playback just records what the rdb said, slot_info does nothing
            open(os.path.join(scripts, "run_playback.sh"), "w").write(
                '#!/bin/bash\ngrep -a -A8 "67D20729" "$1/emu/Project64KVE/Project64.rdb" | grep -a "Counter Factor" > "$1/seen_cf"\n'
                'echo "$RUN $2 $3 $4" > "$1/args"; exit 0\n')
            open(os.path.join(scripts, "setup_slot.sh"), "w").write("#!/bin/bash\necho setup >> \"$1/setups\"\n")
            os.chmod(os.path.join(scripts, "setup_slot.sh"), 0o755)
            open(os.path.join(scripts, "slot_info.py"), "w").write("print('{}')\n")
            os.chmod(os.path.join(scripts, "run_playback.sh"), 0o755)
            slot = os.path.join(tmp, "slot9")
            emu = os.path.join(slot, "emu", "Project64KVE")
            os.makedirs(os.path.join(emu, "Save"))
            open(os.path.join(slot, ".setup-ok"), "w").write("")
            open(os.path.join(emu, "Save", "Kaillera.sra"), "w").write("old save")
            open(os.path.join(emu, "Project64KVE_laa.exe"), "w").write("emulator")
            rdb = (b"[OTHER-ONE-C:45]\r\nCounter Factor=2\r\n\r\n[67D20729-F696774C-C:4A]\r\nGood Name=Smash\r\n"
                   b"Counter Factor=2\r\nSave Type=First\r\n\r\n[NEXT]\r\nCounter Factor=2\r\n")
            open(os.path.join(emu, "Project64.rdb"), "wb").write(rdb)
            tape = os.path.join(tmp, "x.tape")
            tapemod.write_tape(tapemod.build_tape(make_pj64k([inp(block(), block())])), tape)
            subprocess.run([os.path.join(scripts, "run_one.sh"), slot, tape, "runA", "1", "600"], check=True,
                           capture_output=True)
            self.assertIn(b"Counter Factor=1", open(os.path.join(slot, "seen_cf"), "rb").read())
            new = open(os.path.join(emu, "Project64.rdb"), "rb").read()
            self.assertEqual(new, rdb.replace(b"Save\r\nCounter Factor=2", b"Save\r\nCounter Factor=2")
                             .replace(b"Good Name=Smash\r\nCounter Factor=2", b"Good Name=Smash\r\nCounter Factor=1"))
            self.assertEqual(new.count(b"Counter Factor=2"), 2)           # the other sections kept theirs
            self.assertFalse(os.path.exists(os.path.join(emu, "Save", "Kaillera.sra")))   # fresh save
            subprocess.run([os.path.join(scripts, "run_one.sh"), slot, tape, "runB", "3", "600"], check=True,
                           capture_output=True)
            self.assertIn(b"Counter Factor=3", open(os.path.join(slot, "seen_cf"), "rb").read())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class RunOneTermTests(unittest.TestCase):
    def test_term_reaches_the_playback_child_and_waits_for_its_cleanup(self):
        import signal
        tmp = tempfile.mkdtemp(prefix="runone-term-")
        try:
            sc = os.path.join(tmp, "scripts")
            os.makedirs(sc)
            shutil.copy(os.path.join(HERE, "slot", "run_one.sh"), sc)
            shutil.copy(os.path.join(HERE, "slot", "set_cf.py"), sc)
            open(os.path.join(sc, "code_table.py"), "w").write("")
            shutil.copy(os.path.join(HERE, "roms.py"), tmp)
            tape = os.path.join(tmp, "t.tape")
            tapemod.write_tape(tapemod.build_tape(make_pj64k([inp(block(), block())])), tape)
            open(os.path.join(sc, "setup_slot.sh"), "w").write("#!/bin/bash\nexit 0\n")
            open(os.path.join(sc, "slot_info.py"), "w").write("print('{}')\n")
            # a playback that traps TERM like the real one, cleans up slowly, and records it
            open(os.path.join(sc, "run_playback.sh"), "w").write(
                '#!/bin/bash\ntrap \'sleep 1; echo cleaned > "$1/cleaned"; exit 143\' TERM\n'
                'echo $$ > "$1/pb.pid"\nwhile :; do sleep 0.2; done\n')
            for f in ("run_one.sh", "setup_slot.sh", "run_playback.sh"):
                os.chmod(os.path.join(sc, f), 0o755)
            slot = os.path.join(tmp, "slot1")
            emu = os.path.join(slot, "emu", "Project64KVE")
            os.makedirs(emu)
            open(os.path.join(emu, "Project64.rdb"), "wb").write(
                b"[67D20729-F696774C-C:4A]\r\nCounter Factor=2\r\n")
            p = subprocess.Popen([os.path.join(sc, "run_one.sh"), slot, tape, "r", "2", "60"],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            for _ in range(100):
                if os.path.exists(os.path.join(slot, "pb.pid")):
                    break
                time.sleep(0.1)
            child = int(open(os.path.join(slot, "pb.pid")).read())
            os.kill(p.pid, signal.SIGTERM)
            rc = p.wait(20)
            self.assertEqual(rc, 143)
            self.assertTrue(os.path.exists(os.path.join(slot, "cleaned")))     # waited for the cleanup
            with self.assertRaises(OSError):
                os.kill(child, 0)                                              # no orphan
            self.assertFalse(os.path.exists(os.path.join(slot, "run_one.pid")))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(HAVE, "krec/fixtures not available")
class RunKrecTests(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="runkrec-")

    def tearDown(self):
        shutil.rmtree(self.out, ignore_errors=True)

    def test_completed_run_writes_everything(self):
        L = StubLauncher(["ok"])
        man = rk.run_krec("67a0ba010102", 2, self.out, None, launcher=L, src_dir=SRC,
                          cf_table={"67a0ba010102": 2})
        self.assertEqual(man["status"], "completed", man)
        self.assertEqual(man["frames"], 191708)
        self.assertAlmostEqual(L.calls[0]["max"], rk.timeout_for_frames(191708))
        self.assertEqual(L.calls[0]["cf"], 2)
        self.assertEqual(L.calls[0]["slot"], 2)
        d = os.path.join(self.out, "67a0ba010102")
        for f in ("krec.json", "manifest.json", "sidecar.json", "run.log", "67a0ba010102.krec"):
            self.assertTrue(os.path.exists(os.path.join(d, f)), f)
        rmgrs = [f for f in os.listdir(d) if f.endswith(".rmgr")]
        self.assertEqual(rmgrs, ["250203214345-pj64k-cf2-67a0ba010102-1.rmgr"])
        kj = json.load(open(os.path.join(d, "krec.json"), encoding="utf-8"))
        self.assertEqual(kj["matches"][0]["category"], "good")
        self.assertEqual(kj["session"]["cf"], 2)
        sc = json.load(open(os.path.join(d, "sidecar.json"), encoding="utf-8"))
        self.assertIn("mupen archive", sc["cf"]["source"])
        self.assertEqual(len(sc["tape"]["sha256"]), 64)
        self.assertEqual(sc["failed_reads"], 0)
        self.assertEqual(sc["names"]["ports"][0]["basis"], "drop")
        self.assertEqual(sc["names"]["ports"][1]["basis"], "unknown")
        self.assertTrue(sc["names"]["needs_attention"])
        self.assertEqual(sc["names"]["matches"][0]["match"], 1)
        self.assertTrue(sc["names"]["nicks_seen"])
        # batch-level files
        self.assertEqual(rb.write_manifest_csv(self.out), 1)
        self.assertEqual(rb.write_names_tsv(self.out), 1)
        tsv = open(os.path.join(self.out, "NAMES.tsv"), encoding="utf-8").read()
        self.assertIn("67a0ba010102", tsv)
        self.assertIn("[unknown]", tsv)

    def test_hung_run_is_an_error_then_retried_once_by_the_batch(self):
        L = StubLauncher(["timeout", "ok"])
        calls = []

        def runner(sid, slot, out, timeout_s, **kw):
            calls.append(kw["attempt"])
            return rk.run_krec(sid, slot, out, timeout_s, launcher=L, src_dir=SRC, **{
                k: v for k, v in kw.items() if k in ("cf_table", "attempt")})

        b = rb.Batch(["67a0ba010102"], self.out, 1, runner=runner, cf_table={"67a0ba010102": 2},
                     sleep=lambda s: None)
        b.run()
        self.assertEqual(calls, [1, 2])
        rec = rb.load_state(b.state_path)["67a0ba010102"]
        self.assertEqual(rec["status"], "completed")
        self.assertEqual(rec["attempts"], 2)
        # and the first attempt alone was an error
        L2 = StubLauncher(["timeout"])
        man = rk.run_krec("67a0ba010102", 1, tempfile.mkdtemp(dir=self.out), None, launcher=L2, src_dir=SRC)
        self.assertEqual(man["status"], "error")
        self.assertIn("TIMEOUT", man["abnormal_detail"])

    def _run(self, kind):
        L = StubLauncher([kind])
        man = rk.run_krec("67a0ba010102", 1, self.out, None, launcher=L, src_dir=SRC, cf_table={"67a0ba010102": 2})
        return man

    def test_clean_run_with_no_match_is_flagged_not_silent(self):
        man = self._run("empty")
        self.assertEqual(man["status"], "completed")
        self.assertTrue(man["no_matches"])
        kj = json.load(open(os.path.join(self.out, "67a0ba010102", "krec.json"), encoding="utf-8"))
        self.assertTrue(kj["session"]["no_matches"])
        rb.write_manifest_csv(self.out)
        self.assertIn("no_matches", open(os.path.join(self.out, "manifest.csv")).read())

    def test_recorder_count_and_numbering_mismatch_are_errors(self):
        man = self._run("count_mismatch")
        self.assertEqual(man["status"], "error")
        self.assertIn("files=3 but 1", man["abnormal_detail"])
        man = self._run("gap")
        self.assertEqual(man["status"], "error")
        self.assertIn("gaps", man["abnormal_detail"])

    def test_infrastructure_failure_is_its_own_status(self):
        man = self._run("infra")
        self.assertEqual(man["status"], "infra_error")
        self.assertIn("ssh failed", man["error"])

    def test_no_temp_dirs_left_in_the_session_folder(self):
        self._run("ok")
        left = [f for f in os.listdir(os.path.join(self.out, "67a0ba010102")) if f.startswith(("work-", "fetch-"))]
        self.assertEqual(left, [])


class SlotLauncherCommandTests(unittest.TestCase):
    """What is run for the configured host and lease tool."""

    def test_here_without_a_lease_tool(self):
        l = rk.SlotLauncher(root="/w", host="", lease_command="", template="")
        cmd = l.command("/w/slots/slot1", "/w/slots/slot1/in/x.tape", "r1", 2, 100.7)
        self.assertEqual(cmd, ["env", "PJ64KVE_NORENDER=1", os.path.join(HERE, "slot", "run_one.sh"), "/w/slots/slot1",
                               "/w/slots/slot1/in/x.tape", "r1", "2", "100"])

    def test_other_host_template_and_lease_tool(self):
        l = rk.SlotLauncher(root="/w", host="box", user="", lease_command="", template="/t")
        cmd = l.command("/w/slots/slot1", "T", "r1", 2, 100)
        self.assertEqual(cmd[0], "ssh")
        self.assertEqual(cmd[cmd.index("box"):][:5], ["box", "env", "TEMPLATE=/t", "PJ64KVE_NORENDER=1",
                                                        "/w/src/pj64kve/slot/run_one.sh"])
        l = rk.SlotLauncher(root="/w", host="box", agent="me", klass="low", template="",
                            lease_command="/bin/lease run --host {host} --class {class} --who {who} --agent {agent} --")
        cmd = l.command("/w/slots/slot1", "T", "r1", 2, 100)
        self.assertEqual(cmd[:15], ["/bin/lease", "run", "--host", "box", "--class", "low", "--who", "pj64kve-r1",
                                    "--agent", "me", "--", "env", "PJ64KVE_EXPECT_LEASE=1", "PJ64KVE_NORENDER=1",
                                    "/w/src/pj64kve/slot/run_one.sh"])

    def test_a_root_with_spaces_or_relative_is_refused(self):
        for root in ("/a b", "relative", "", "/a;rm"):
            with self.assertRaises(ValueError):
                rk.SlotLauncher(root=root, host="")

    @unittest.skipUnless(shutil.which("rsync"), "rsync not installed")
    def test_playing_here_copies_the_tape_runs_the_job_and_fetches_the_output(self):
        with tempfile.TemporaryDirectory() as d:
            job = os.path.join(d, "run_one.sh")
            with open(job, "w") as f:
                f.write('#!/bin/sh\n: > "$1/in/$3.started"\nmkdir -p "$1/out/$3"\ncp "$2" "$1/out/$3/copy"\n')
            os.chmod(job, 0o755)
            tape = os.path.join(d, "x.tape")
            with open(tape, "w") as f:
                f.write("tape bytes")
            l = rk.SlotLauncher(root=os.path.join(d, "root"), host="", lease_command="", template="")
            l.run_one_path = lambda: job
            r = l.play(1, tape, "r1", 2, 100, lambda m: None, wall_limit=60, poll_s=0.2)
            self.assertEqual((r["rc"], r["started"], r["infra"]), (0, True, None), r)
            with open(os.path.join(r["fetched"], "copy")) as f:
                self.assertEqual(f.read(), "tape bytes")
            self.assertFalse(os.path.exists(os.path.join(l.slot_dir(1), "out", "r1")))


class MarkerLauncher:
    """A successful playback that recorded no match, with the plugin's RENDER_MODE (None: a stale plugin)."""

    def __init__(self, draw, marker, rc=0, text=""):
        self.draw, self.marker, self.rc, self.text = draw, marker, rc, text

    def play(self, slot, tape_path, run_name, cf, max_seconds, log, wall_limit):
        tape = tapemod.read_tape(tape_path)
        d = tempfile.mkdtemp(prefix="fetch-", dir=os.path.dirname(tape_path))
        os.makedirs(os.path.join(d, "rmgr"))
        open(os.path.join(d, "PJ64KVE_DONE"), "w").close()
        with open(os.path.join(d, "rmgr", "RECORDER_DONE"), "w") as f:
            f.write("files=0 frames=%d aborted=0 bad_layout=0\n" % sum(
                isinstance(e, tapemod.Values) for e in tape.events))
        if self.marker:
            with open(os.path.join(d, "rmgr", "RENDER_MODE"), "w") as f:
                f.write(self.marker + "\n")
        return {"rc": self.rc, "text": self.text, "fetched": d}


class RenderModeTests(unittest.TestCase):
    """The mode that counts is the one the plugin reports, not the one that was asked for."""

    SKIPPED = "mode=norender skipped=90 forwarded=0"

    def convert(self, launcher):
        with tempfile.TemporaryDirectory() as d:
            krec = os.path.join(d, "600000000102.krec")
            with open(krec, "wb") as f:
                f.write(make_pj64k([inp(block(), block())] * 100, stamp=0x60000000))
            man = rk.run_krec("600000000102", 1, os.path.join(d, "out"), None, launcher=launcher, krec_path=krec)
            sess = os.path.join(d, "out", "600000000102")
            sidecar = None
            if os.path.exists(os.path.join(sess, "sidecar.json")):
                with open(os.path.join(sess, "sidecar.json"), encoding="utf-8") as f:
                    sidecar = json.load(f)
            with open(os.path.join(sess, "run.log"), encoding="utf-8") as f:
                return man, sidecar, f.read()

    def test_confirmed_no_drawing_is_recorded(self):
        man, sidecar, log = self.convert(MarkerLauncher(False, self.SKIPPED))
        self.assertEqual(man["status"], "completed", man)
        self.assertEqual(sidecar["render"], {"asked": "no drawing", "plugin": {
            "mode": "norender", "skipped": 90, "forwarded": 0}})
        self.assertIn("plugin reported", log)

    def test_unconfirmed_no_drawing_fails_the_run(self):
        for marker in (None, "mode=draw skipped=0 forwarded=90", "mode=norender skipped=89 forwarded=1"):
            man, sidecar, _log = self.convert(MarkerLauncher(False, marker))
            self.assertEqual(man["status"], "infra_error", marker)
            self.assertIn("no drawing was asked", man["error"])
            self.assertIsNone(sidecar)

    def test_a_krec_that_ends_before_the_first_display_list_is_complete(self):
        man = self.convert(MarkerLauncher(False, "mode=norender skipped=0 forwarded=0"))[0]
        self.assertEqual((man["status"], man["match_count"]), ("completed", 0), man)

    def test_drawing_accepts_a_plugin_that_says_nothing_but_not_one_that_skips(self):
        for marker in (None, "mode=draw skipped=0 forwarded=90"):
            self.assertEqual(self.convert(MarkerLauncher(True, marker))[0]["status"], "completed", marker)
        self.assertEqual(self.convert(MarkerLauncher(True, self.SKIPPED))[0]["status"], "infra_error")

    def test_the_runner_script_stopping_early_is_reported_in_its_words(self):
        text = "NO-DRAWING NOT CONFIRMED by the video plugin: rebuild it\nrun_one rc=8"
        man = self.convert(MarkerLauncher(False, None, rc=8, text=text))[0]
        self.assertEqual(man["status"], "infra_error")
        self.assertIn("NO-DRAWING NOT CONFIRMED", man["error"])

    def test_the_job_is_told_the_mode_either_way(self):
        for draw, want in ((True, "PJ64KVE_NORENDER=0"), (False, "PJ64KVE_NORENDER=1")):
            l = rk.SlotLauncher(root="/w", host="", lease_command="", template="", draw=draw, env={"A": "1"})
            self.assertEqual(l.command("/w/s", "T", "r", 2, 1)[:3], ["env", want, "A=1"])

    def test_the_batch_passes_its_drawing_choice_on(self):
        for draw, want in ((None, False), (True, True), (False, True)):
            seen = []

            def runner(sid, slot, out, timeout_s, **kw):
                seen.append(kw)
                return {"session": sid, "status": "completed", "match_count": 0, "categories": {}}
            with tempfile.TemporaryDirectory() as d:
                rb.Batch(["a"], d, 1, runner=runner, sleep=lambda s: None, draw=draw).run()
            self.assertEqual(("draw" in seen[0], seen[0].get("draw")), (want, draw))

    def batch(self, manifests, sessions="abcdefgh"):
        """Run a batch whose playbacks return these manifests in turn -> (batch, result)."""
        todo = list(manifests)

        def runner(sid, slot, out, timeout_s, **kw):
            kind = todo.pop(0) if todo else "ok"
            man = {"session": sid, "status": "completed", "match_count": 0, "categories": {}}
            if kind == "setup":
                man.update(status="infra_error", error="infrastructure: stale", setup_failure=True)
            if kind == "yield":
                man["yield_rc"] = 10
            return man
        self.d = tempfile.mkdtemp(prefix="batch-")
        self.addCleanup(shutil.rmtree, self.d, True)
        b = rb.Batch(list(sessions), self.d, 1, runner=runner, sleep=lambda s: None)
        return b, b.run()

    def test_three_setup_failures_in_a_row_stop_the_batch(self):
        _b, res = self.batch(["setup"] * 3)
        self.assertEqual((res["setup_failed"], res["yielded"], res["remaining"]), (True, False, 8))
        _b, res = self.batch(["setup", "setup", "ok", "setup", "setup"])
        self.assertEqual((res["setup_failed"], res["remaining"]), (False, 0))

    def main(self, result, problems=()):
        with tempfile.TemporaryDirectory() as d:
            sessions = os.path.join(d, "s.txt")
            with open(sessions, "w") as f:
                f.write("a\n")
            with mock.patch.object(rb, "Batch") as B, mock.patch.object(rb.rk, "sync_tools"), \
                    mock.patch.object(rb.rk, "dll_problems", return_value=list(problems)), \
                    mock.patch.object(rb, "other_runs", return_value=[]), \
                    mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                    mock.patch("sys.stdout", new_callable=io.StringIO):
                B.return_value.run.return_value = result
                rc = rb.main(["--sessions", sessions, "--out", os.path.join(d, "o"), "--slots", "1"])
            return rc, err.getvalue(), B

    def test_exit_codes_tell_stopped_from_finished(self):
        done = {"remaining": 0, "stopped": None, "gave_up": [], "yielded": False, "setup_failed": False}
        rc, err, B = self.main(done)
        self.assertEqual(rc, 0)
        self.assertIn("run_batch: config: ", err)
        self.assertTrue(any("config: " in c.args[0] for c in B.return_value.log.call_args_list))
        rc, err, B = self.main(dict(done, remaining=3, stopped="yield requested", yielded=True))
        self.assertEqual(rc, 10)
        self.assertIn("STOPPED, not finished", err.strip().splitlines()[-1])
        self.assertIn("3 sessions remain", B.return_value.log.call_args_list[-1].args[0])
        self.assertEqual(self.main(dict(done, remaining=3, stopped="3 playbacks", setup_failed=True))[0], 8)

    def test_a_stale_dll_stops_a_batch_before_it_starts(self):
        rc, err, B = self.main({}, problems=["x.dll is missing"])
        self.assertEqual(rc, 7)
        self.assertIn("x.dll is missing", err)
        B.assert_not_called()

    def test_a_yield_is_recorded_as_one(self):
        _b, res = self.batch(["ok", "yield"])
        self.assertEqual((res["yielded"], res["remaining"]), (True, 6))

    def test_config_values(self):
        probe = ("import sys; sys.path.insert(0, %r); sys.path.insert(0, %r); import run_krec as k; "
                 "print(k.DEFAULT_DRAW)" % (HERE, os.path.join(HERE, "..", "pj64k-archive")))
        with tempfile.TemporaryDirectory() as d:
            for text, want in (("", "False"), ("[runner]\ndraw = yes\n", "True"), ("[runner]\ndraw = no\n", "False"),
                               ("[runner]\ndraw = maybe\n", "")):
                ini = os.path.join(d, "c.ini")
                with open(ini, "w") as f:
                    f.write(text)
                r = subprocess.run([sys.executable, "-B", "-c", probe], capture_output=True, text=True,
                                   env=dict(os.environ, PJ64KREC2RMGR_CONFIG=ini))
                self.assertEqual(r.stdout.strip(), want, r.stderr)

    def test_stale_and_missing_dlls_are_named(self):
        with tempfile.TemporaryDirectory() as d:
            for folder, dll, sources in rk.DLLS:
                os.makedirs(os.path.join(d, folder, "build"))
                for name in sources.split():
                    with open(os.path.join(d, folder, name), "w") as f:
                        f.write(name)
                open(os.path.join(d, folder, "build", dll), "w").close()
                subprocess.run("cat %s | sha256sum > build/%s.sources" % (sources, dll), shell=True,
                               cwd=os.path.join(d, folder), check=True)
            self.assertEqual(rk.stale_dlls("", "", d), [])
            with open(os.path.join(d, "pj64kve", "gfxwrap", "ring.h"), "a") as f:
                f.write("changed")
            os.remove(os.path.join(d, "pj64kve", "stub", "build", "kailleraclient.dll"))
            got = rk.stale_dlls("", "", d)
        self.assertEqual(len(got), 2, got)
        self.assertTrue(all("rebuild it: make -C" in g for g in got), got)

    def test_the_makefiles_stamp_the_same_sources(self):
        for folder, _dll, sources in rk.DLLS:
            with open(os.path.join(HERE, "..", folder, "Makefile"), encoding="utf-8") as f:
                self.assertIn("cat %s | sha256sum" % sources, f.read())


class PlaybackGateTests(unittest.TestCase):
    """run_playback.sh with stand-ins for Wine and Xvfb: no drawing needs the plugin's confirmation."""

    def play(self, marker, then=""):
        with tempfile.TemporaryDirectory() as d:
            slot, bin_ = os.path.join(d, "slot"), os.path.join(d, "bin")
            os.makedirs(bin_)
            os.makedirs(os.path.join(slot, "emu", "Project64KVE", "Plugin"))
            for path in (os.path.join(slot, ".setup-ok"),
                         os.path.join(slot, "emu", "Project64KVE", "Plugin", "PJ64KVEWrap.dll")):
                open(path, "w").close()
            tape = os.path.join(d, "x.tape")
            tapemod.write_tape(tapemod.build_tape(make_pj64k([inp(block(), block())] * 10)), tape)
            fake = {"wineserver": "exit 0\n", "Xvfb": "echo 99 >&5\nexec sleep 60\n",
                    "wine": 'o=$(dirname "$PJ64KVE_TAPE")\n' + (
                        'echo "%s" > "$o/rmgr/RENDER_MODE"\n' % marker if marker else "")
                    + 'echo "PJ64KVEWrap: RDRAM attached" > "$o/rmgr/recorder.log"\n'
                    + then + ('sleep 1; : > "$o/rmgr/RECORDER_DONE"; : > "$o/PJ64KVE_DONE"\n' if marker else "")
                    + "exec sleep 60\n"}
            for name, body in fake.items():
                with open(os.path.join(bin_, name), "w") as f:
                    f.write("#!/bin/sh\n" + body)
                os.chmod(os.path.join(bin_, name), 0o755)
            env = dict(os.environ, PATH=bin_ + os.pathsep + os.environ["PATH"], PJ64KVE_NORENDER="1", RUN="r")
            env.pop("PJ64KVE_SLOT_LOCK_HELD", None)
            return subprocess.run(["bash", os.path.join(HERE, "slot", "run_playback.sh"), slot, tape, "30"],
                                  capture_output=True, text=True, env=env, timeout=90)

    @unittest.skipUnless(os.path.isdir("/dev/shm"), "no /dev/shm")
    def test_a_stale_plugin_stops_the_playback_at_once(self):
        r = self.play(None)
        self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
        self.assertIn("NO-DRAWING NOT CONFIRMED", r.stdout)

    @unittest.skipUnless(os.path.isdir("/dev/shm"), "no /dev/shm")
    @unittest.skipUnless(os.path.isdir("/dev/shm"), "no /dev/shm")
    def test_the_mode_is_not_checked_again_once_confirmed(self):
        # stress: the marker is emptied and rewritten thousands of times while the script polls
        r = self.play("mode=norender skipped=1 forwarded=0",
                      then='sleep 1; end=$(($(date +%s) + 4)); while [ $(date +%s) -lt $end ]; do '
                           ': > "$o/rmgr/RENDER_MODE"; echo "mode=norender skipped=2 forwarded=0" > "$o/rmgr/RENDER_MODE"; '
                           'done\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_confirming_plugin_plays_on(self):
        r = self.play("mode=norender skipped=1 forwarded=0")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class SlotLauncherTimingTests(unittest.TestCase):
    """The playback limit counts from the job's start marker, not from the time queued in the lease tool."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="reslaunch-")
        self.tape = os.path.join(self.tmp, "x.tape")
        open(self.tape, "w").write("t")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def launcher(self, job_seconds, marker_after, never=False):
        res = os.path.join(self.tmp, "res")
        open(res, "w").write("#!/bin/bash\nsleep %s\necho job finished\n" % job_seconds)
        os.chmod(res, 0o755)
        l = rk.SlotLauncher(lease_command=res, root=self.tmp, host="", template="")
        t0 = time.time()
        l.cmds = []

        def ssh(*cmd, timeout=300):
            l.cmds.append(cmd)
            rc = 0
            if cmd[0] == "test":
                rc = 0 if (not never and time.time() - t0 >= marker_after) else 1
            return type("R", (), {"returncode": rc, "stdout": "", "stderr": ""})()
        l._ssh = ssh
        return l

    def play(self, l, wall_limit, **kw):
        import unittest.mock as mock
        ok = type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        with mock.patch.object(rk.subprocess, "run", lambda *a, **k: ok):
            return l.play(1, self.tape, "r1", 2, 100, lambda m: None, wall_limit=wall_limit, poll_s=0.3, **kw)

    def test_queue_time_is_not_counted_against_the_wall_limit(self):
        l = self.launcher(job_seconds=4, marker_after=3)          # queued 3 s, then 1 s of job, limit 2 s
        r = self.play(l, wall_limit=2)
        self.assertEqual(r["rc"], 0)
        self.assertTrue(r["started"])
        self.assertIsNone(r["infra"])

    def test_playback_over_the_limit_is_stopped_and_the_slot_cleaned(self):
        l = self.launcher(job_seconds=30, marker_after=0.5)
        t = time.time()
        r = self.play(l, wall_limit=1.5)
        self.assertLess(time.time() - t, 15)
        self.assertEqual(r["rc"], 124)
        self.assertTrue(any("run_one.pid" in " ".join(c) for c in l.cmds if c[0] == "bash"))   # remote stop issued

    def test_job_that_never_starts_is_infrastructure(self):
        l = self.launcher(job_seconds=0, marker_after=0, never=True)
        r = self.play(l, wall_limit=5)
        self.assertTrue(r["infra"])
        self.assertFalse(r["started"])

    def test_fetch_timeout_is_infrastructure(self):
        import unittest.mock as mock
        l = self.launcher(job_seconds=0, marker_after=0)
        calls = []

        def run(*a, **k):
            calls.append(a[0][0])
            if len(calls) > 1:                      # the tape copy works, the final fetch times out
                raise rk.subprocess.TimeoutExpired("rsync", 900)
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        with mock.patch.object(rk.subprocess, "run", run):
            r = l.play(1, self.tape, "r1", 2, 100, lambda m: None, wall_limit=5, poll_s=0.3)
        self.assertIn("fetch timed out", r["infra"])

    def test_queue_limit(self):
        l = self.launcher(job_seconds=30, marker_after=0, never=True)
        r = self.play(l, wall_limit=5, queue_limit=1)
        self.assertTrue(r["infra"])


class FakeBoard:
    def __init__(self):
        self.release_after = None      # release becomes true after this many release checks
        self.checks = 0
        self.claims, self.frees, self.renews = [], [], []
        self.renew_fails = 0
        self.busy = False
        self.alive = True

    def release_requested(self):
        self.checks += 1
        return self.release_after is not None and self.checks > self.release_after

    def claim(self, desc, cores, progress, ttl=3600):
        self.claims.append((desc, cores, progress))
        return "claim%d" % len(self.claims)

    def renew(self, cid, ttl=3600):
        self.renews.append(cid)
        if self.renew_fails:
            self.renew_fails -= 1
            raise RuntimeError("renew refused")

    def priority_active(self):
        return self.busy

    def claim_alive(self, cid):
        return self.alive

    def free(self, cid):
        self.frees.append(cid)


def fake_runner(log, status="completed"):
    def runner(sid, slot, out, timeout_s, **kw):
        log.append((sid, slot, kw.get("klass"), kw.get("attempt")))
        os.makedirs(os.path.join(out, sid), exist_ok=True)
        return {"session": sid, "status": status, "elapsed_sec": 1.0, "match_count": 1,
                "categories": {"good": 1}, "cf": 2, "cf_source": "x", "yield_rc": 0}
    return runner


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="batch-")

    def tearDown(self):
        shutil.rmtree(self.out, ignore_errors=True)

    def test_resume_skips_completed_sessions(self):
        with open(os.path.join(self.out, "state.jsonl"), "w") as f:
            f.write(json.dumps({"session": "a", "status": "completed"}) + "\n")
            f.write(json.dumps({"session": "b", "status": "error"}) + "\n")
        log = []
        b = rb.Batch(["a", "b", "c"], self.out, 1, runner=fake_runner(log), sleep=lambda s: None)
        b.run()
        self.assertEqual([x[0] for x in log], ["c"])          # a done; b is an error and counts as done
        log2 = []
        b = rb.Batch(["a", "b", "c", "d"], self.out, 1, runner=fake_runner(log2), retry_errors=True,
                     sleep=lambda s: None)
        b.run()
        self.assertEqual(sorted(x[0] for x in log2), ["b", "d"])   # c is done now; b retried

    def test_error_retried_once_then_recorded(self):
        log = []
        b = rb.Batch(["a"], self.out, 1, runner=fake_runner(log, "error"), sleep=lambda s: None)
        b.run()
        self.assertEqual([x[3] for x in log], [1, 2])
        rec = rb.load_state(b.state_path)["a"]
        self.assertEqual((rec["status"], rec["attempts"]), ("error", 2))

    def test_release_request_stops_between_krecs(self):
        board = FakeBoard()
        board.release_after = 2                  # the first krec's pre-checks pass, then a request arrives
        log = []
        b = rb.Batch(["a", "b", "c", "d"], self.out, 1, board=board, runner=fake_runner(log),
                     sleep=lambda s: None)
        res = b.run()
        self.assertGreaterEqual(len(log), 1)
        self.assertLess(len(log), 4)
        self.assertIn("release request", res["stopped"])
        self.assertEqual(board.frees, board.frees and ["claim%d" % len(board.claims)])   # claim freed at the end
        self.assertTrue(board.claims[-1][2].endswith("state.jsonl"))
        done = rb.load_state(b.state_path)
        self.assertEqual(len(done), len(log))

    def test_yield_flag_of_a_lease_stops_the_batch(self):
        log = []

        def runner(sid, slot, out, timeout_s, **kw):
            m = fake_runner(log)(sid, slot, out, timeout_s, **kw)
            m["yield_rc"] = 10
            return m
        b = rb.Batch(["a", "b", "c"], self.out, 1, runner=runner, sleep=lambda s: None)
        res = b.run()
        self.assertEqual(len(log), 1)
        self.assertIn("yield", res["stopped"])

    def _peak(self, board, n_sessions, slots, busy_mid=None):
        lock = threading.Lock()
        st = {"cur": 0, "peak": 0, "started": 0}
        gate = threading.Event()

        def runner(sid, slot, out, timeout_s, **kw):
            with lock:
                st["cur"] += 1
                st["started"] += 1
                st["peak"] = max(st["peak"], st["cur"])
                if board.busy and st["started"] > (busy_mid or 0):
                    st["after"] = max(st.get("after", 0), st["cur"])    # krecs started after the priority owner came
                if busy_mid and st["started"] == busy_mid:
                    board.busy = True
            time.sleep(0.15)
            with lock:
                st["cur"] -= 1
            return fake_runner([])(sid, slot, out, timeout_s, **kw)
        b = rb.Batch(["s%d" % i for i in range(n_sessions)], self.out, slots, board=board, runner=runner,
                     sleep=lambda s: time.sleep(0.01), allow_check_s=0)
        b.run()
        return st

    def test_priority_claim_limits_to_three_and_absence_allows_four(self):
        board = FakeBoard()
        board.busy = True
        self.assertEqual(self._peak(board, 8, 4)["peak"], 3)
        shutil.rmtree(self.out)
        board.busy = False
        self.assertEqual(self._peak(board, 12, 4)["peak"], 4)

    def test_priority_appearing_mid_run_stops_new_fourth_but_not_the_running_one(self):
        board = FakeBoard()
        st = self._peak(board, 12, 4, busy_mid=4)     # the priority owner shows up as the 4th krec starts
        self.assertEqual(st["peak"], 4)                 # the 4th was allowed to run, to its end
        self.assertLessEqual(st["after"], 3)            # no 4th starts once the priority owner holds a claim
        self.assertEqual(st["started"], 12)             # and every session still got done
        self.assertEqual(len(rb.load_state(os.path.join(self.out, "state.jsonl"))), 12)

    def test_all_workers_use_the_configured_job_class(self):
        board = FakeBoard()
        log = []
        b = rb.Batch(["a", "b", "c", "d", "e"], self.out, 4, board=board, runner=fake_runner(log),
                     sleep=lambda s: None)
        b.run()
        self.assertEqual({x[2] for x in log}, {rk.DEFAULT_CLASS})
        self.assertEqual(sorted(x[0] for x in log), ["a", "b", "c", "d", "e"])

    def test_claim_cores_follow_running_workers_and_are_freed(self):
        board = FakeBoard()
        gate = threading.Event()

        def runner(sid, slot, out, timeout_s, **kw):
            gate.wait(5)
            return fake_runner([])(sid, slot, out, timeout_s, **kw)
        clock = [0.0]
        b = rb.Batch(["a", "b"], self.out, 2, board=board, runner=runner, reclaim_min_s=0, renew_every_s=10 ** 9,
                     clock=lambda: clock.__setitem__(0, clock[0] + 1) or clock[0])
        t = threading.Thread(target=b.run)
        t.start()
        for _ in range(200):
            if any(c[1] == 6 for c in board.claims):
                break
            time.sleep(0.02)
        gate.set()
        t.join(20)
        self.assertIn(6, [c[1] for c in board.claims])        # 2 workers running -> 6 cores
        self.assertEqual(board.frees[-1], "claim%d" % len(board.claims))

    def test_renew_backs_off_and_reclaims_a_vanished_claim(self):
        board = FakeBoard()
        board.renew_fails = 10
        board.alive = False
        gate = threading.Event()

        def runner(sid, slot, out, timeout_s, **kw):
            gate.wait(5)
            return fake_runner([])(sid, slot, out, timeout_s, **kw)
        clock = [0.0]
        b = rb.Batch(["a"], self.out, 1, board=board, runner=runner, reclaim_min_s=10 ** 9, renew_every_s=5,
                     clock=lambda: clock.__setitem__(0, clock[0] + 3) or clock[0])
        t = threading.Thread(target=b.run)
        t.start()
        for _ in range(300):
            if len(board.claims) >= 2:
                break
            time.sleep(0.02)
        gate.set()
        t.join(20)
        self.assertGreaterEqual(len(board.claims), 2)          # re-claimed after the failed renew
        self.assertLess(len(board.renews), 6)                  # and not spammed

    def test_single_instance_lock(self):
        f = rb.lock_out_dir(self.out)
        try:
            with self.assertRaises(rb.BatchLocked):
                rb.lock_out_dir(self.out)
        finally:
            f.close()
        rb.lock_out_dir(self.out).close()

    def test_infra_error_is_retried_after_backoff_and_on_resume(self):
        calls, sleeps = [], []

        def runner(sid, slot, out, timeout_s, **kw):
            calls.append(kw["attempt"])
            st = "infra_error" if len(calls) == 1 else "completed"
            return {"session": sid, "status": st, "match_count": 0, "categories": {}, "error": "ssh"}
        b = rb.Batch(["a"], self.out, 1, runner=runner, sleep=sleeps.append, infra_backoff_s=7)
        b.run()
        self.assertEqual(calls, [1, 1])                         # no immediate second attempt of the same call
        self.assertIn(7, sleeps)
        states = [json.loads(x) for x in open(b.state_path)]
        self.assertEqual([x["status"] for x in states], ["infra_error", "completed"])
        # an infra_error left in the state is retried on resume, even without --retry-errors
        with open(b.state_path, "a") as f:
            f.write(json.dumps({"session": "z", "status": "infra_error"}) + "\n")
        log = []
        rb.Batch(["a", "z"], self.out, 1, runner=fake_runner(log), sleep=lambda s: None).run()
        self.assertEqual([x[0] for x in log], ["z"])

    def test_infra_gives_up_after_max_tries_in_a_run(self):
        calls = []

        def runner(sid, slot, out, timeout_s, **kw):
            calls.append(1)
            return {"session": sid, "status": "infra_error", "match_count": 0, "categories": {}}
        b = rb.Batch(["a"], self.out, 1, runner=runner, sleep=lambda s: None, infra_max=3)
        b.run()
        self.assertEqual(len(calls), 3)

    def test_state_file_torn_line_repaired_and_tolerated(self):
        p = os.path.join(self.out, "state.jsonl")
        with open(p, "w") as f:
            f.write(json.dumps({"session": "a", "status": "completed"}) + '\n{"session": "b", "stat')
        self.assertEqual(set(rb.load_state(p)), {"a"})
        log = []
        b = rb.Batch(["a", "b"], self.out, 1, runner=fake_runner(log), sleep=lambda s: None)
        b.run()
        lines = open(p).read().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(json.loads(lines[-1])["session"], "b")      # appended on its own line
        self.assertEqual([x[0] for x in log], ["b"])

    def test_infra_backoff_sleep_wakes_every_30s_and_stops_on_release(self):
        board = FakeBoard()
        sleeps = []
        b = rb.Batch(["a"], self.out, 1, board=board, runner=fake_runner([]), sleep=sleeps.append)
        b._interruptible_sleep(100)
        self.assertEqual(sleeps, [30.0, 30.0, 30.0, 10.0])
        sleeps.clear()
        board.release_after = board.checks + 2
        b._interruptible_sleep(300)
        self.assertLess(len(sleeps), 4)
        self.assertTrue(b.stop.is_set())

    def test_leftover_work_dirs_are_swept(self):
        d = os.path.join(self.out, "s1", "work-abc", "fetch-x")
        os.makedirs(d)
        open(os.path.join(d, "f"), "w").close()
        self.assertEqual(rb.sweep_work_dirs(self.out), 1)
        self.assertFalse(os.path.exists(os.path.join(self.out, "s1", "work-abc")))

    def test_port_summary_and_names_tsv_column(self):
        table = [{"match": 1, "ports": [{"port": 1, "character": 9, "falls": 3, "kos": 2, "non_neutral_input": True},
                                        {"port": 2, "character": 3, "falls": 2, "kos": 3, "non_neutral_input": True}]},
                 {"match": 2, "ports": [{"port": 1, "character": 9, "falls": 1, "kos": 3, "non_neutral_input": True},
                                        {"port": 2, "character": 1, "falls": 3, "kos": 1, "non_neutral_input": False}]}]
        s = rb.port_summary(table)
        self.assertEqual(s[1], "Pikachu x2; 2 matches, falls 4, KOs 5")
        self.assertIn("Fox x1", s[2])
        sd = os.path.join(self.out, "sx")
        os.makedirs(sd)
        json.dump({"names": {"needs_attention": True, "ports": [{"port": 1, "name": "", "basis": "unknown"},
                                                                  {"port": 2, "name": "n", "basis": "drop"}],
                             "nicks_seen": [], "notes": [], "matches": table}}, open(os.path.join(sd, "sidecar.json"), "w"))
        rb.write_names_tsv(self.out)
        txt = open(os.path.join(self.out, "NAMES.tsv"), encoding="utf-8").read()
        self.assertIn("port_summary", txt.splitlines()[0])
        self.assertIn("P1: Pikachu x2", txt)

    def test_manifest_csv_and_names_are_rebuilt(self):
        log = []
        b = rb.Batch(["a"], self.out, 1, runner=fake_runner(log), sleep=lambda s: None)
        b.run()
        self.assertTrue(os.path.exists(os.path.join(self.out, "manifest.csv")))
        self.assertTrue(os.path.exists(os.path.join(self.out, "NAMES.tsv")))


if __name__ == "__main__":
    unittest.main()
