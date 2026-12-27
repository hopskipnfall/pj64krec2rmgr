#!/usr/bin/env python3
"""Give the slot's own copy of the emulator room for more compiled code blocks.

With "Self-modifying code Method=Check Memory & cache" (Smash Remix, see roms.py) the emulator notes every block it
compiles in a table of 50,000 entries, and starts over only when its code buffer is full. A long session fills
the table first, and the emulator stops at a "Max Code blocks reached" box. This changes the table's size and its
limit, two constants; what the emulator does up to the old limit is the same.

  code_table.py EXE      idempotent; an emulator without exactly these instructions is left alone
"""
import os
import struct
import sys

OLD, NEW, ENTRY = 50_000, 2_000_000, 16     # the code buffer (20 MB) is full, and the count reset, before 2 million
# instructions around each constant: PUSH size; PUSH EBX; CALL [VirtualAlloc]  /  INC EAX; MOV [count],EAX; CMP EAX,limit; JNZ
PLACES = ((b"\x68", ENTRY, b"\x53\xff\x15\xa8\x00\x46\x00\xa3\x78\xd1\x48\x00"),
          (b"\x40\xa3\xf4\x13\x49\x00\x3d", 1, b"\x75"))


def enlarge(data: bytes):
    """-> data with the larger table, or None when this is not the emulator the change was made for."""
    out = data
    for before, unit, after in PLACES:
        old, new = (before + struct.pack("<I", n * unit) + after for n in (OLD, NEW))
        if out.count(old) + out.count(new) != 1:
            return None
        out = out.replace(old, new)
    return out


def main(argv):
    path = argv[1]
    with open(path, "rb") as f:
        data = f.read()
    out = enlarge(data)
    if out is None:
        print("code_table: unknown emulator version, left as it is: long Smash Remix krecs may stop early")
    elif out != data:
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(out)
        os.replace(tmp, path)
        print("code_table: room for %d code blocks" % NEW)


if __name__ == "__main__":
    main(sys.argv)
