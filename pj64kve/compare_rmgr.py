#!/usr/bin/env python3
"""Compare two v7 .rmgr files frame by frame (inputs, stage, characters, states).
  compare_rmgr.py MINE.rmgr THEIRS.rmgr
Prints one JSON object. Reads only; uses rmgr_write's struct definitions."""
import json
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "rmgr-resim"))
import rmgr_write as W  # noqa: E402


def load(path):
    with open(path, "rb") as f:
        data = f.read()
    magic, version, fam, _, family, good, client, rec_ms, ulen, clen, fid = W._S_HEADER.unpack_from(data, 0)
    raw = zlib.decompress(data[W._S_HEADER.size:W._S_HEADER.size + clen])
    n = raw[1]
    sizes = {raw[2 + 3 * i]: struct.unpack_from("<H", raw, 3 + 3 * i)[0] for i in range(n)}
    i = 2 + 3 * n
    out = dict(version=version, family_version=fam, client=client.split(b"\0")[0].decode(), good=good.split(b"\0")[0].decode(),
               rec_ms=rec_ms, file_id=fid.hex(), inputs={}, states={}, countdown_frames=set(), pause_events=0, settings=None, end=None, result=None, cheats=[], names=None, slots=None)
    while i < len(raw):
        code = raw[i]
        i += 1
        body = raw[i:i + sizes[code]]
        i += sizes[code]
        if code == W.EV_INPUT:
            f, port, btn, sx, sy = W._S_INPUT.unpack(body)
            if f >= 0:          # the ongoing match; the pre-match countdown (frame < 0) is not compared
                out["inputs"][(f, port)] = (btn, sx, sy)
            else:
                out["countdown_frames"].add(f)
        elif code == W.EV_STATE:
            v = W._S_STATE.unpack(body)
            if v[0] >= 0:
                out["states"][(v[0], v[1])] = v[2:]      # char, action, x, y, facing, vx, vy, damage, stocks, ...
        elif code == W.EV_PAUSE_FRAME:
            out["pause_events"] += 1
        elif code == W.EV_SETTINGS:
            out["settings"] = W._S_SETTINGS.unpack(body)
        elif code == W.EV_MATCH_END:
            out["end"] = W._S_END.unpack(body)
        elif code == W.EV_RESULT:
            out["result"] = W._S_RESULT.unpack(body)
        elif code == W.EV_CHEAT_CODE:
            out["cheats"].append(W._S_CHEAT.unpack(body))
        elif code == W.EV_MATCH_START:
            out["names"] = [body[k * 32:(k + 1) * 32].split(b"\0")[0].decode("utf-8", "replace") for k in range(4)]
            out["slots"] = list(body[128:132])
    return out


def compare(a, b):
    frames_a = max([k[0] for k in a["states"]] or [-1]) + 1
    frames_b = max([k[0] for k in b["states"]] or [-1]) + 1
    n = min(frames_a, frames_b)
    keys = sorted(set(k for k in a["inputs"] if k[0] < n) | set(k for k in b["inputs"] if k[0] < n))
    in_diff = [k for k in keys if a["inputs"].get(k) != b["inputs"].get(k)]
    st_diff = {"action": 0, "pos": 0, "damage": 0, "stocks": 0, "frames_with_any": 0}
    first = None
    bad_frames = set()
    maxdx = 0.0
    for k in sorted(set(a["states"]) & set(b["states"])):
        if k[0] >= n:
            continue
        sa, sb = a["states"][k], b["states"][k]
        d = False
        if sa[1] != sb[1]: st_diff["action"] += 1; d = True
        dx = max(abs(sa[2] - sb[2]), abs(sa[3] - sb[3]))
        maxdx = max(maxdx, dx)
        if dx > 0.01: st_diff["pos"] += 1; d = True
        if sa[7] != sb[7]: st_diff["damage"] += 1; d = True
        if sa[8] != sb[8]: st_diff["stocks"] += 1; d = True
        if d:
            bad_frames.add(k[0])
            if first is None: first = k[0]
    st_diff["frames_with_any"] = len(bad_frames)
    sa_, sb_ = a["settings"], b["settings"]
    return dict(frames_mine=frames_a, frames_theirs=frames_b, compared=n,
                version_mine=(a["version"], a["family_version"]), version_theirs=(b["version"], b["family_version"]),
                stage_mine=sa_[0], stage_theirs=sb_[0], chars_mine=list(sa_[8:12]), chars_theirs=list(sb_[8:12]),
                input_events_compared=len(keys), input_mismatches=len(in_diff), first_input_mismatch=(in_diff[0] if in_diff else None),
                state_diffs=st_diff, first_state_diff_frame=first, max_pos_diff=round(maxdx, 4),
                result_mine=a["result"], result_theirs=b["result"], end_mine=a["end"], end_theirs=b["end"],
                cheats_mine=len(a["cheats"]), cheats_theirs=len(b["cheats"]),
                countdown_frames_mine=len(a["countdown_frames"]), countdown_frames_theirs=len(b["countdown_frames"]),
                pause_events_mine=a["pause_events"], pause_events_theirs=b["pause_events"])


if __name__ == "__main__":
    print(json.dumps(compare(load(sys.argv[1]), load(sys.argv[2])), default=str))
