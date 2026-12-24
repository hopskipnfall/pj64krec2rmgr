"""Tests for localconfig.py. Run: python3 -I test_localconfig.py"""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PROBE = ("import sys; sys.path.insert(0, %r); import localconfig as c, players; "
         "print(players.USER_NAMES, c.get('board', 'agent', 'dflt'), players.is_user_nick('Invented@x'))" % HERE)


def probe(config):
    env = dict(os.environ, PJ64KREC2RMGR_CONFIG=config)
    return subprocess.run([sys.executable, "-B", "-c", PROBE], capture_output=True, text=True, env=env)


class LocalConfigTests(unittest.TestCase):
    def test_nicknames_come_from_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.ini")
            with open(p, "w", encoding="utf-8") as f:
                f.write("[players]\nuser = Invented, れい\n")
            r = probe(p)
        self.assertEqual(r.stdout.strip(), "('invented', 'れい') dflt True", r.stderr)

    def test_the_example_file_configures_no_one(self):
        r = probe(os.path.join(HERE, "..", "pj64krec2rmgr.example.ini"))
        self.assertEqual(r.stdout.strip(), "() pj64krec2rmgr False", r.stderr)

    def test_a_named_file_that_is_missing_is_an_error(self):
        r = probe("/nonexistent/c.ini")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("does not exist", r.stderr)


if __name__ == "__main__":
    unittest.main()
