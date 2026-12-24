#!/usr/bin/env python3
"""Set "Counter Factor" for the Japanese Smash 64 ROM in Project64.rdb (byte-exact otherwise).

  set_cf.py RDB CF      prints "cf=N" when the section already has / now has that value
"""
import re
import sys

SECTION = b"[67D20729-F696774C-C:4A]"


def set_cf(data: bytes, cf: int) -> bytes:
    start = data.find(SECTION)
    if start < 0:
        raise SystemExit("set_cf: section %s not in the rom database" % SECTION.decode())
    nxt = data.find(b"\n[", start + len(SECTION))
    end = len(data) if nxt < 0 else nxt
    body = data[start:end]
    new, n = re.subn(rb"(?m)^Counter Factor=\d+", b"Counter Factor=%d" % cf, body, count=1)
    if n != 1:
        raise SystemExit("set_cf: no Counter Factor line in the section")
    return data[:start] + new + data[end:]


def main(argv):
    path, cf = argv[1], int(argv[2])
    if not 1 <= cf <= 6:
        raise SystemExit("set_cf: cf out of range")
    with open(path, "rb") as f:
        data = f.read()
    out = set_cf(data, cf)
    if out != data:
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(out)
        import os
        os.replace(tmp, path)
    print("cf=%d" % cf)


if __name__ == "__main__":
    main(sys.argv)
