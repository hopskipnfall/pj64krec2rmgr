"""Tests for check_repo.py. Run: python3 scripts/test_check_repo.py"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_repo  # noqa: E402


class CheckRepoTests(unittest.TestCase):
    def findings(self, files, words=()):
        with tempfile.TemporaryDirectory() as d:
            for name, data in files.items():
                with open(os.path.join(d, name), "wb") as f:
                    f.write(data)
            return check_repo.check(d, sorted(files), list(words))

    def test_types_by_extension_and_by_content(self):
        pe = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0"
        got = self.findings({"a.krec": b"text", "b.txt": b"KRC1....", "c.txt": b"RMGR", "d.txt": pe,
                             "e.txt": b"\x80\x37\x12\x40", "f.py": b"print()\n"})
        self.assertEqual(sorted({g.split(":")[0] for g in got}), ["a.krec", "b.txt", "c.txt", "d.txt", "e.txt"])

    def test_private_words_are_found_but_not_printed(self):
        text = "one\nInvented here\nreinvented\nＩＮＶＥＮＴＥＤ 甲乙\n".encode()
        got = self.findings({"a.txt": text}, ["invented", "甲乙"])
        self.assertEqual(got, ["a.txt:2: private word #1", "a.txt:4: private word #1", "a.txt:4: private word #2"])


if __name__ == "__main__":
    unittest.main()
