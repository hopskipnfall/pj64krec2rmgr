"""run_one.sh takes the slot lock first and holds it through setup and playback (stubbed steps; no
emulator). Run: python3 -I pj64kve/test_slot_lock.py"""
import fcntl
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SLOT_SRC = os.path.join(HERE, "slot")

PROBE = r'''
probe() {  # $1 label: is the slot lock held by someone else, is fd 9 inherited
    exec 8>"$SLOT/.lock"
    if flock -n 8; then l=free; else l=held; fi
    exec 8>&-
    if [ -e /proc/$$/fd/9 ]; then f=fd9; else f=nofd9; fi
    echo "$1 $l $f held_env=${PJ64KVE_SLOT_LOCK_HELD:-}" >> "$SLOT/probe.txt"
}
'''


class RunOneLockTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="lock-")
        self.bin = os.path.join(self.d, "bin")
        os.makedirs(self.bin)
        shutil.copy(os.path.join(SLOT_SRC, "run_one.sh"), self.bin)
        for name, body in {
            "setup_slot.sh": 'SLOT=$1; ' + PROBE + 'probe setup; touch "$SLOT/.setup-ok"; exit ${SETUP_RC:-0}\n',
            "run_playback.sh": 'SLOT=$1; ' + PROBE + 'probe playback; mkdir -p "$SLOT/out/$RUN"; exit ${PLAY_RC:-0}\n',
        }.items():
            with open(os.path.join(self.bin, name), "w") as f:
                f.write("#!/bin/bash\n" + body)
            os.chmod(os.path.join(self.bin, name), 0o755)
        with open(os.path.join(self.bin, "set_cf.py"), "w") as f:
            f.write("import sys\nopen(sys.argv[1] + '.cf', 'w').write(sys.argv[2])\n")
        open(os.path.join(self.bin, "code_table.py"), "w").close()
        with open(os.path.join(self.bin, "slot_info.py"), "w") as f:
            f.write("print('{}')\n")
        self.slot = os.path.join(self.d, "slot")
        os.makedirs(os.path.join(self.slot, "emu", "Project64KVE", "Save"))
        open(os.path.join(self.slot, "emu", "Project64KVE", "Save", "a.sra"), "w").write("save")
        open(os.path.join(self.slot, "emu", "Project64KVE", "Project64.rdb"), "w").write("rdb")
        self.tape = os.path.join(self.d, "x.tape")
        open(self.tape, "w").write("t")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def run_one(self, **env):
        return subprocess.run(["bash", os.path.join(self.bin, "run_one.sh"), self.slot, self.tape, "r1", "2", "60"],
                              capture_output=True, text=True, env=dict(os.environ, **env), timeout=60)

    def test_lock_is_held_during_setup_and_playback_and_not_inherited(self):
        r = self.run_one()
        self.assertEqual(r.returncode, 0, r.stderr)
        probe = open(os.path.join(self.slot, "probe.txt")).read().splitlines()
        self.assertEqual(probe, ["setup held nofd9 held_env=" + self.slot,
                                 "playback held nofd9 held_env=" + self.slot])
        self.assertFalse(os.path.exists(os.path.join(self.slot, "run_one.pid")))
        # released afterwards
        with open(os.path.join(self.slot, ".lock"), "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_busy_slot_exits_7_and_touches_nothing(self):
        with open(os.path.join(self.slot, ".lock"), "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            before = sorted(os.listdir(self.slot))
            r = self.run_one()
            self.assertEqual(r.returncode, 7, r.stderr)
            self.assertIn("busy", r.stderr)
            self.assertEqual(sorted(os.listdir(self.slot)), before)
            self.assertFalse(os.path.exists(os.path.join(self.slot, "in")))
            self.assertFalse(os.path.exists(os.path.join(self.slot, "run_one.pid")))
            self.assertFalse(os.path.exists(os.path.join(self.slot, "probe.txt")))
            self.assertFalse(os.path.exists(os.path.join(self.slot, "emu", "Project64KVE", "Project64.rdb.cf")))
            self.assertTrue(os.path.exists(os.path.join(self.slot, "emu", "Project64KVE", "Save", "a.sra")))

    def test_failed_setup_releases_the_lock(self):
        r = self.run_one(SETUP_RC="1")
        self.assertEqual(r.returncode, 8)
        with open(os.path.join(self.slot, ".lock"), "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_run_playback_alone_still_takes_its_own_lock(self):
        src = open(os.path.join(SLOT_SRC, "run_playback.sh")).read()
        self.assertIn('[ "${PJ64KVE_SLOT_LOCK_HELD:-}" != "$SLOT" ]', src)
        os.makedirs(self.slot, exist_ok=True)
        open(os.path.join(self.slot, ".setup-ok"), "w").close()
        env = {k: v for k, v in os.environ.items() if k != "PJ64KVE_SLOT_LOCK_HELD"}
        with open(os.path.join(self.slot, ".lock"), "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            r = subprocess.run(["bash", os.path.join(SLOT_SRC, "run_playback.sh"), self.slot, self.tape, "5"],
                               capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(r.returncode, 7, r.stderr)
            # a stale value for another slot does not skip the lock
            r = subprocess.run(["bash", os.path.join(SLOT_SRC, "run_playback.sh"), self.slot, self.tape, "5"],
                               capture_output=True, text=True, env=dict(env, PJ64KVE_SLOT_LOCK_HELD="/other"),
                               timeout=60)
            self.assertEqual(r.returncode, 7, r.stderr)

    def test_every_child_of_run_one_gets_fd9_closed(self):
        src = open(os.path.join(SLOT_SRC, "run_one.sh")).read()
        self.assertIn('"$@" 9>&- &', src)

    def test_a_missing_lease_id_is_warned_about_only_when_a_lease_is_expected(self):
        env = {k: "" for k in ("LEASE_BIN", "LEASE_ID", "PJ64KVE_EXPECT_LEASE")}
        self.assertNotIn("WARNING", self.run_one(**env).stdout)
        env["PJ64KVE_EXPECT_LEASE"] = "1"
        self.assertIn("requests to yield the machine are IGNORED", self.run_one(**env).stdout)
        env.update(LEASE_BIN="true", LEASE_ID="1")
        self.assertNotIn("WARNING", self.run_one(**env).stdout)


class RingNameTests(unittest.TestCase):
    def test_slots_of_different_roots_get_different_rings(self):
        with open(os.path.join(SLOT_SRC, "run_playback.sh"), encoding="utf-8") as f:
            line = next(x for x in f if x.strip().startswith("RING=/dev/shm/"))

        def ring(slot):
            return subprocess.run(["bash", "-c", line.strip().split(";")[0] + '; echo "$RING"'], capture_output=True,
                                  text=True, check=True, env=dict(os.environ, SLOT=slot)).stdout.strip()
        a, b = ring("/srv/one/slots/slot1"), ring("/srv/two/slots/slot1")
        self.assertNotEqual(a, b)
        self.assertTrue(a.startswith("/dev/shm/pj64krec2rmgr-slot1-") and a.endswith(".ring"), a)
        self.assertEqual(a, ring("/srv/one/slots/slot1"))


if __name__ == "__main__":
    unittest.main()
