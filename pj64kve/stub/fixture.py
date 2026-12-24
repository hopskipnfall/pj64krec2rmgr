#!/usr/bin/env python3
"""Make the fixture of `make test`: a tape and the text dump of its events.

    fixture.py KREC OUT.tape OUT.expected     (KREC "" = a small synthetic krec)
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "pj64k-archive"))
import tape  # noqa: E402


def synthetic():
    from test_convert import block, inp, make_pj64k
    from test_layouts import chat, drop
    records = [inp(block(b"\x80\x00\x10\x20"), block()), (1, b""), chat("甲[CF2]", "こんにちは")]
    records += [inp(block(bytes([0, 0, i % 80, 0])), block(bytes([0x80, 0, 0, i % 80]))) for i in range(2000)]
    records += [drop("テスト", 2), inp(block(), block())]
    return make_pj64k(records)


def main(krec, out_tape, out_text):
    if krec:
        with open(krec, "rb") as f:
            data = f.read()
    else:
        print("fixture: no KREC given, using a synthetic krec")
        data = synthetic()
    t = tape.build_tape(data)
    tape.write_tape(t, out_tape)
    with open(out_text, "w") as f:
        for e in t.events:
            if isinstance(e, tape.Values):
                f.write("V %s\n" % e.data.hex())
            elif isinstance(e, tape.Chat):
                f.write("C %s %s\n" % (e.nick.hex(), e.msg.hex()))
            else:
                f.write("D %s %d\n" % (e.nick.hex(), e.player))


if __name__ == "__main__":
    main(*sys.argv[1:4])
