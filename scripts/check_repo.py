#!/usr/bin/env python3
"""Fail if the repository tracks something that must not be published.

    check_repo.py [--words FILE] [ROOT]

Checks every file `git ls-files` lists (as it is in the working tree):
  * forbidden types by extension: ROMs, krecs, replays, saves, binaries, tapes, logs, state files;
  * the same by content: N64 ROM, krec (KRC0/KRC1), .rmgr, tape and Windows program magic, and
    any file with a NUL byte;
  * private words, in contents and file names, from FILE (default: private_words.txt at the top
    of the repository, git-ignored; one term per line, # comments). Case and full/half width are
    ignored; a term of Latin letters or digits only matches as a whole word.
Standard library only. Exit 0 clean, 1 findings, 2 cannot check.
"""
import argparse
import os
import re
import struct
import subprocess
import sys
import unicodedata

FORBIDDEN_EXTENSIONS = {
    ".z64", ".n64", ".v64", ".rom", ".ndd",
    ".krec", ".rmgr",
    ".sra", ".eep", ".fla", ".mpk", ".sav", ".srm", ".sram", ".st", ".pj",
    ".dll", ".exe", ".so", ".o", ".obj", ".a", ".lib", ".pyc", ".class",
    ".zip", ".7z", ".rar", ".gz", ".xz", ".zst",
    ".tape", ".ring", ".log", ".state", ".jsonl", ".pkl", ".sqlite",
}
MAGICS = (
    (b"\x80\x37\x12\x40", "N64 ROM (z64)"),
    (b"\x37\x80\x40\x12", "N64 ROM (v64)"),
    (b"\x40\x12\x37\x80", "N64 ROM (n64)"),
    (b"KRC0", "krec"),
    (b"KRC1", "krec"),
    (b"RMGR", ".rmgr replay"),
    (b"PJTAPE01", "tape"),
)


def bad_content(data):
    """What forbidden kind the bytes are, or None."""
    for magic, what in MAGICS:
        if data.startswith(magic):
            return what
    if data[:2] == b"MZ" and len(data) >= 0x40:
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        if data[pe:pe + 4] == b"PE\0\0":
            return "Windows program (PE)"
    if b"\0" in data:
        return "binary file"
    return None


def fold(text):
    return unicodedata.normalize("NFKC", text).casefold()


def load_words(path):
    with open(path, encoding="utf-8-sig") as f:
        return [w.strip() for w in f if w.strip() and not w.startswith("#")]


def word_pattern(word):
    w = fold(word)
    if w.isascii():
        return re.compile(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])")
    return re.compile(re.escape(w))


def check(root, files, words):
    """-> list of findings. A private word is reported by its number in the list, never printed."""
    findings = []
    patterns = [word_pattern(w) for w in words]
    for rel in files:
        ext = os.path.splitext(rel)[1].lower()
        if ext in FORBIDDEN_EXTENSIONS:
            findings.append("%s: forbidden file type %s" % (rel, ext))
        path = os.path.join(root, rel)
        if os.path.islink(path):
            findings.append("%s: symbolic link" % rel)
            continue
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            findings.append("%s: cannot read (%s)" % (rel, e))
            continue
        what = bad_content(data)
        if what:
            findings.append("%s: content is a %s" % (rel, what))
        lines = fold(data.decode("utf-8", "replace")).split("\n")
        name = fold(rel)
        for n, pat in enumerate(patterns, 1):
            if pat.search(name):
                findings.append("%s: file name has private word #%d" % (rel, n))
            for k, line in enumerate(lines, 1):
                if pat.search(line):
                    findings.append("%s:%d: private word #%d" % (rel, k, n))
    return findings


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check that nothing tracked here is unfit to publish.")
    ap.add_argument("root", nargs="?", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    ap.add_argument("--words", help="list of private words (default: ROOT/private_words.txt if present)")
    a = ap.parse_args(argv)
    r = subprocess.run(["git", "-C", a.root, "ls-files", "-z"], capture_output=True)
    if r.returncode:
        print("check_repo: git ls-files failed: %s" % r.stderr.decode(errors="replace"), file=sys.stderr)
        return 2
    files = [f for f in r.stdout.decode().split("\0") if f]
    path = a.words or os.path.join(a.root, "private_words.txt")
    words = []
    if a.words or os.path.exists(path):
        try:
            words = load_words(path)
        except OSError as e:
            print("check_repo: %s" % e, file=sys.stderr)
            return 2
    else:
        print("check_repo: no private word list; only file types are checked")
    findings = check(a.root, files, words)
    for line in findings:
        print(line)
    print("check_repo: %d files, %d private words, %d findings" % (len(files), len(words), len(findings)))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
