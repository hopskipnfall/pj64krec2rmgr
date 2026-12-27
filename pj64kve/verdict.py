"""The "doubtful" rules of the PJ64KVE converter.

classify_match(rmgr_path, tape, match_index) -> {"category": "good"|"doubtful"|"skipped",
"reasons": [codes], "details": {...}}

A match is doubtful, never silently passed, when any of these holds:
  length_mismatch        its length differs from the krec-derived estimate by more than
                         LENGTH_LONG_LIMIT / LENGTH_SHORT_LIMIT frames, unless the START test or a
                         later match that ends where the estimate does (too short; see
                         clear_quick_rematches), or the second look at its end (too long) clears it
  no_results_screen      it did not reach a results screen (MatchEnd reason is not "normal")
  abnormal_playback_end  the emulator run ended abnormally (timeout, stall, error marker)
  failed_reads           the recorder reported a memory-read failure (bad RDRAM layout)
  desync_heuristic       the frozen inspect_signals heuristic calls it desync (two or more signs; a
                         match with one sign only gets the flag "desync_possible")
  player_drop            a drop record sits inside the match's stretch of the tape
  invalid_settings       the match's settings are impossible for the game (a stage id that is not a
                         stage, a seated character that cannot be picked): the recorder read memory
                         that is not a match (seen once: stage 64, all characters 0)
  go_not_aligned         the match's recorded inputs could not be followed on the tape, so its
                         length could not be checked (a flag, not a pass)
A match with a CPU-controlled seat is "skipped". The result also carries "unverified": True when the
frozen heuristic could not judge the match (not a 2-player match, or under 30 s): its category is not
changed, but nobody checked it for desync.

The match's position on the tape comes from its own recorded inputs: the controller words
the recorder read from game memory are found again in the tape's values (the same index the
stand-in client served them at), searching from the time the recorder opened the match (the
file's recordedAt carries the tape frame, see capture.py build_meta). Paused frames use up tape
but are not match frames, so the inputs are followed through the whole match and the paused
stretches are taken out of the tape before its length is estimated.
"""
import hashlib
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "pj64k-archive"))
sys.path.insert(0, _HERE)
import check  # noqa: E402
import inspect_extract  # noqa: E402
import inspect_signals  # noqa: E402
import rmgr  # noqa: E402
import tape as tapemod  # noqa: E402
import roms  # noqa: E402

BLOCK = 24
SYNC_FLAG = 0x04
RAW_FLAG = 0x01          # sent with the controller plugin's "raw data" on: the block holds the joybus
RAW_READ = b"\x01\x04\x01"     # command and its answer from byte 4, and this command reads the controller
LENGTH_LONG_LIMIT = 600          # replay longer than the estimate: 10 s
LENGTH_SHORT_LIMIT = 1200        # replay shorter: 20 s. The estimate runs on while players still move
                                 # their sticks after GAME SET; matches 10-20 s short trip the desync
                                 # heuristic no more often than matches of the right length (1%)
LONG_RECHECK_MIN = 2700          # too long by 45 s or more: the estimate may have taken players standing
                                 # still for the end, so look for an end near the replay's own end. On
                                 # matches with a known end, one also turned up near a made-up end 45 s or
                                 # more later in 5-10% of cases, but in 44-49% at 15-20 s, so not below this
LONG_RECHECK_NEAR = 600          # ... within this many frames of it
MIN_HEURISTIC_FRAMES = 1800      # 30 s: the heuristic was validated on 1v1 matches at least this long
FROZEN_SHA256_PREFIX = "a4cc37b3"
ALIGN_BACK = 120          # frames before the recorded open index to start the search
ALIGN_FORWARD = 3000      # ... and how far after it (the countdown is several hundred)
ALIGN_WINDOW = 1200       # match frames compared
ALIGN_MIN_ACTIVE = 40     # non-neutral frames needed for an unambiguous alignment (a match this short
                          # has nothing to align and nothing to length-check: it is flagged anyway)
DROP_SLACK = 60
START_BIT = 0x10000000    # in a tape_words word
FOLLOW_BLOCK = 30         # match frames compared at a time when following the inputs on the tape
FOLLOW_MIN_DISTINCT = 5   # different inputs a block needs; stiller blocks fit in too many places
FOLLOW_MAX_PAUSE = 36000  # longest pause looked for: 10 minutes
FOLLOW_MIN_SHARE = 0.9    # blocks that must be found


def tape_words(tape):
    """One list of per-port controller words per tape value (zero-length values are all-zero rows),
    in the layout the mupen archive used (buttons<<16 | stickX<<8 | stickY; cheat-sync blocks
    read as no buttons). Raw data blocks keep the word elsewhere: see RAW_FLAG."""
    n = tape.num_players
    rows = []
    zero = [0] * n
    for ev in tape.events:
        if not isinstance(ev, tapemod.Values):
            continue
        d = ev.data
        if not d:
            rows.append(zero)
            continue
        row = []
        for p in range(n):
            b = d[p * BLOCK:(p + 1) * BLOCK]
            if len(b) < BLOCK or b[1] & SYNC_FLAG:
                row.append(0)
            elif b[1] & RAW_FLAG:
                row.append(int.from_bytes(b[7:11], "big") if b[4:7] == RAW_READ else 0)
            else:
                row.append((b[12] << 24) | (b[13] << 16) | (b[14] << 8) | b[15])
        rows.append(row)
    return rows


def tape_markers(tape):
    """(drops, total_values): drops = [(values_index, port_slot, nick_bytes)]."""
    drops, idx = [], 0
    for ev in tape.events:
        if isinstance(ev, tapemod.Values):
            idx += 1
        elif isinstance(ev, tapemod.Drop):
            drops.append((idx, ev.player, ev.nick))
    return drops, idx


def open_index(m, tape):
    """The tape frame the recorder opened this match at (from recordedAt), or None."""
    ms = m.header.recorded_at_ms
    if not ms or not tape.epoch:
        return None
    return int(round((ms - tape.epoch * 1000) * 60.0 / 1000.0))


def _match_words(m):
    """port -> {frame: buttons<<16 | sx&255<<8 | sy&255}."""
    out = {}
    for p in range(4):
        if m.inputs[p]:
            out[p] = {f: ((b & 0xFFFF) << 16) | ((sx & 0xFF) << 8) | (sy & 0xFF)
                      for f, b, sx, sy in m.inputs[p]}
    return out


def align_go(rows, m, open_idx):
    """(tape index of the match's frame 0 or None, why)."""
    cols = _match_words(m)
    if not cols or open_idx is None:
        return None, "no inputs or no recordedAt"
    ports = sorted(cols)
    nframes = min(ALIGN_WINDOW, min(len(cols[p]) for p in ports))
    active = [f for f in range(nframes) if any(cols[p].get(f, 0) for p in ports)]
    if len(active) < ALIGN_MIN_ACTIVE:
        return None, "only %d non-neutral frames in the first %d" % (len(active), nframes)
    probe = active[:: max(1, len(active) // 48)][:48]
    n = len(rows)
    best, best_score = None, -1
    lo, hi = max(0, open_idx - ALIGN_BACK), open_idx + ALIGN_FORWARD
    for d in range(lo, hi):
        if d + nframes > n:
            break
        ok = 0
        for f in probe:
            row = rows[d + f]
            for p in ports:
                if p < len(row) and row[p] != cols[p].get(f, 0):
                    break
            else:
                ok += 1
        if ok > best_score:
            best, best_score = d, ok
    if best is None or best_score < 0.9 * len(probe):
        return None, "best alignment matched %d of %d probe frames" % (max(best_score, 0), len(probe))

    def full(d):
        return sum(1 for f in active
                   if all(rows[d + f][p] == cols[p].get(f, 0) for p in ports if p < len(rows[d + f])))
    cands = [d for d in range(max(lo, best - 3), best + 4) if d + nframes <= n]
    sc, _, d = max((full(d), -abs(d - best), d) for d in cands)
    if sc < 0.9 * len(active):
        return None, "alignment verified on %d of %d active frames" % (sc, len(active))
    return d, "aligned (%d/%d active frames)" % (sc, len(active))


def _frames(m):
    if m.final_frame is not None:
        return max(m.final_frame, 0)       # -1: the match ended before GO
    return max((len(m.states[p]) for p in range(4)), default=0)


def follow_inputs(rows, m, start, max_first):
    """Follow the match's inputs on the tape from about ``start`` -> (go, gaps, why).

    go: tape index of match frame 0. gaps: [(frame, length)]: before that match frame, ``length`` tape
    rows were not match frames (a pause). go is None when the inputs cannot be followed. The first
    block may start up to ``max_first`` rows after ``start`` (a pause right after GO)."""
    cols = _match_words(m)
    if not cols or not rows:
        return None, [], "no inputs"
    ports = sorted(cols)
    if any(p >= len(rows[0]) for p in ports):
        ports = [p for p in ports if p < len(rows[0])]
    nframes = min(len(cols[p]) for p in ports) if ports else 0
    words = [tuple(cols[p].get(f, 0) for p in ports) for f in range(nframes)]
    n = len(rows)

    def same(f, d):
        row = rows[d + f]
        return all(row[p] == w for p, w in zip(ports, words[f]))

    def fits(f, d):
        if d + f < 0 or d + f + FOLLOW_BLOCK > n:
            return False
        bad = 0
        for x in range(f, f + FOLLOW_BLOCK):
            if not same(x, d):
                bad += 1
                if bad > 1:
                    return False
        return True

    blocks = [f for f in range(0, nframes - FOLLOW_BLOCK + 1, FOLLOW_BLOCK)
              if len(set(words[f:f + FOLLOW_BLOCK])) >= FOLLOW_MIN_DISTINCT]
    go = cur = None
    gaps, found, missed, done = [], 0, 0, 0     # done: frames before this one are placed at cur
    for f in blocks:
        lo = max(0, start) if cur is None else cur
        reach = max_first if cur is None else FOLLOW_MAX_PAUSE
        d = next((d for d in range(lo, min(lo + reach, n - f - FOLLOW_BLOCK) + 1) if fits(f, d)), None)
        if d is None:
            missed += 1
            if len(blocks) - missed < FOLLOW_MIN_SHARE * len(blocks):
                break                               # it can only fail now: do not search every block
            continue
        found += 1
        if cur is None:
            go = d
        elif d != cur:
            at = done                               # the pause starts where the old position stops fitting
            while at < f and same(at, cur):
                at += 1
            gaps.append((at, d - cur))
        cur, done = d, f + FOLLOW_BLOCK
    why = "inputs followed for %d of %d blocks" % (found, len(blocks))
    if go is None or found < FOLLOW_MIN_SHARE * len(blocks):
        return None, [], why
    return go, gaps, why


def without_pauses(rows, go, gaps):
    """The tape rows with the paused stretches (follow_inputs' gaps) taken out, and with the START
    presses that began and ended them: one left over would make the next press look like an unpause."""
    if not gaps:
        return rows
    out, pos, shift, cuts = [], 0, 0, []
    for at, length in gaps:
        cut = go + at + shift
        out.extend(rows[pos:cut])
        cuts.append(len(out))
        pos, shift = cut + length, shift + length
    out.extend(rows[pos:])
    for c in cuts:
        for step, i in ((-1, c - 1), (1, c)):
            while 0 <= i < len(out) and any(w & START_BIT for w in out[i]):
                out[i] = [w & ~START_BIT for w in out[i]]
                i += step
    return out


def later_end(rows, nports, go, frames, hold):
    """An end of the match on the tape within LONG_RECHECK_NEAR frames of the replay's own, or None."""
    skip = max(0, frames - LONG_RECHECK_NEAR)
    est, mode = check.estimate_match_length(rows, nports, go + skip, **hold)
    if est is None or mode == "eof" or abs(est + skip - frames) > LONG_RECHECK_NEAR:
        return None
    return est + skip


def ports_summary(m):
    """Per port: character, whether it had any non-neutral input, stocks, falls, KOs (2p only)."""
    out = []
    chars = (m.settings or {}).get("characters") or [None] * 4
    for p in range(4):
        seated = m.slot_types[p] != 2
        st = m.states[p]
        entry = {"port": p + 1, "seated": seated,
                 "character": chars[p] if seated else None, "slot_type": m.slot_types[p]}
        if seated:
            entry["non_neutral_input"] = any(b or sx or sy for _, b, sx, sy in m.inputs[p])
            if len(st):
                entry["stocks_start"] = st.stocks[0]
                entry["stocks_final"] = st.stocks[-1]
                entry["falls"] = sum(1 for i in range(1, len(st)) if st.stocks[i] < st.stocks[i - 1])
                entry["damage_final"] = st.damage[-1]
        out.append(entry)
    seated = [e for e in out if e["seated"] and "falls" in e]
    for e in seated:
        e["kos"] = sum(o["falls"] for o in seated if o is not e) if len(seated) == 2 else None
    return out


def invalid_settings(settings, slot_types, profile=None):
    """Why a match's settings cannot be a match of the ROM, or None. settings: the rmgr settings dict.
    Smash Remix uses nearly every stage number, so there only the characters are checked
    (0x1B and 0x1C are not fighters: "random" and "none")."""
    max_character = profile.max_character if profile else max(rmgr.VANILLA_PLAYABLE)
    if not settings:
        return None
    stage = settings.get("stage")
    if stage is not None and stage not in rmgr.VANILLA_STAGES and not (profile and profile.remix_layout):
        return "stage %s" % stage
    chars = settings.get("characters") or []
    for i, c in enumerate(chars[:4]):
        if c is not None and i < len(slot_types) and slot_types[i] != 2 and (c > max_character or c in (0x1B, 0x1C)):
            return "character %s in port %d" % (c, i + 1)
    return None


def clear_quick_rematches(entries):
    """Clear length_mismatch where the krec's estimate ran on through a quick rematch.

    The estimate ends at the first stretch without stick motion. Players who start the next match at once
    (Smash Remix's Salty Runback) leave none, so it ends with that next match, or a later one. A match is
    cleared only if a following match ends where the estimate does, and neither it nor any match up to there
    shows another sign of trouble (how the playback as a whole ended does not count). At least one of the two
    must have been checked for a desync.

    entries: a session's match entries (run_krec._match_entry), in order; changed in place."""
    def sound(m, allowed):
        return (m["category"] != "skipped" and m.get("end_reason") == 1 and m.get("go_idx") is not None
                and set(m["reasons"]) <= allowed and "desync_possible" not in (m.get("flags") or ()))

    def end_of(m):
        return m["go_idx"] + m["frames"] + sum(n for _, n in m.get("pauses") or ())

    joined = {"abnormal_playback_end", "length_mismatch"}
    own = {"abnormal_playback_end"}
    for i in range(len(entries) - 1, -1, -1):       # last first: a cleared match can vouch for the one before
        m = entries[i]
        if "length_mismatch" not in m["reasons"] or not sound(m, joined) or m["length_diff"] >= 0:
            continue
        estimated = end_of(m) - m["length_diff"]
        for later in entries[i + 1:]:
            if not sound(later, own) or later.get("open_idx") is None or later["open_idx"] >= estimated:
                break
            if m.get("unverified") and later.get("unverified"):
                continue        # nothing has checked either of them for a desync
            if -LENGTH_SHORT_LIMIT <= end_of(later) - estimated <= LENGTH_LONG_LIMIT:
                m["reasons"].remove("length_mismatch")
                m["category"] = "doubtful" if m["reasons"] else "good"
                m["length_recheck"] = {"result": "cleared", "rematch": later["match"]}
                break


def classify_match(rmgr_path, tape, match_index, *, run=None, rows=None, go_idx=None):
    """Category and reasons for one recorded match.

    rmgr_path: a path or an already parsed rmgr.Match.
    run: optional dict about the whole emulator run:
         {"abnormal": bool, "abnormal_detail": str, "failed_reads": int}.
    rows / go_idx: precomputed tape_words(tape) / the match's frame 0 on the tape."""
    m = rmgr_path if isinstance(rmgr_path, rmgr.Match) else rmgr.load(rmgr_path)
    run = run or {}
    reasons, details = [], {"match": match_index}
    frames = _frames(m)
    details["frames"] = frames
    details["ports"] = ports_summary(m)
    if m.settings:
        chars = m.settings.get("characters") or [None] * 4
        details["stage"] = m.settings.get("stage")
        details["characters"] = [c if m.slot_types[i] != 2 else None for i, c in enumerate(chars)]
    if 1 in m.slot_types:
        details["player_type"] = "cpu"
        return {"category": "skipped", "reasons": ["cpu_player"], "details": details, "unverified": True}
    details["player_type"] = "human"
    profile = roms.profile_for_game(tape.game_name)
    bad = invalid_settings(m.settings, m.slot_types, profile)
    if bad:
        reasons.append("invalid_settings")
        details["invalid_settings"] = bad

    if rows is None:
        rows = tape_words(tape)
    open_idx = open_index(m, tape)
    details["open_idx"] = open_idx
    if go_idx is None:
        go_idx, why = align_go(rows, m, open_idx)
        gaps = []
        if go_idx is not None:
            # the start is known; look for pauses later in the match
            go2, found, _ = follow_inputs(rows, m, go_idx, 0)
            if go2 == go_idx:
                gaps = found
        elif open_idx is not None:
            # a pause inside the stretch align_go compares
            go_idx, gaps, why2 = follow_inputs(rows, m, open_idx, ALIGN_FORWARD + FOLLOW_MAX_PAUSE)
            why = why2 if go_idx is not None else "%s; %s" % (why, why2)
        details["go_basis"] = why
    else:
        gaps = []
        details["go_basis"] = "given"
    details["go_idx"] = go_idx

    # length against the krec estimate
    if go_idx is None:
        reasons.append("go_not_aligned")
    else:
        start_hold = m.start_hold or (profile.start_hold if profile else 1)
        hold = {"start_hold": start_hold} if start_hold > 1 else {}
        live = without_pauses(rows, go_idx, gaps)
        if gaps:
            details["pauses"] = [list(g) for g in gaps]
        expected, mode = check.estimate_match_length(live, tape.num_players, go_idx, **hold)
        details["expected_frames"] = expected
        details["expected_mode"] = mode
        if expected is not None:
            ld = frames - expected
            details["length_diff"] = ld
            if ld < -LENGTH_LONG_LIMIT:
                burst = check.start_burst_after_end(live, tape.num_players, go_idx, frames, expected, **hold)
                if burst is not None:
                    details["length_recheck"] = {"result": "cleared", "start_burst_frame": burst}
                elif ld < -LENGTH_SHORT_LIMIT:
                    reasons.append("length_mismatch")
            elif ld > LENGTH_LONG_LIMIT:
                end = later_end(live, tape.num_players, go_idx, frames, hold) if ld >= LONG_RECHECK_MIN else None
                if end is not None:
                    details["length_recheck"] = {"result": "cleared", "later_end_frame": end}
                else:
                    reasons.append("length_mismatch")

    details["end_reason"] = m.end_reason
    flags = []
    if m.end_reason != 1:
        # A match that ends by an in-game abort (pause-quit/reset, or a quiet stretch) while the krec
        # goes on is a real match, as in the mupen archive ("no_contest"): good, flagged. Without
        # such an end on the tape (krec ran out inside the match, or no estimate) it stays doubtful.
        if details.get("expected_mode") in ("abort", "quiet"):
            flags.append("no_contest")
        else:
            reasons.append("no_results_screen")
    if run.get("abnormal"):
        reasons.append("abnormal_playback_end")
        details["abnormal_detail"] = run.get("abnormal_detail")
    if run.get("failed_reads", 0) > 0:
        reasons.append("failed_reads")
        details["failed_reads"] = run["failed_reads"]

    unverified = False
    ev = inspect_extract.extract_for_match(m)
    ports2 = [p for p in range(4) if len(m.states[p]) > 0]
    if len(ports2) == 2 and ev["n"] >= MIN_HEURISTIC_FRAMES:
        res = inspect_signals.analyse(ev)
        details["heuristic"] = {"verdict": res["verdict"], "signals": res["region_signals"],
                                "region_start": res["region_start"], "onset_region": res["onset_region"]}
        if res["verdict"] == "desync":
            reasons.append("desync_heuristic")
        elif res["verdict"] == "possible":
            flags.append("desync_possible")
    else:
        details["heuristic"] = {"verdict": "unverified",
                                "why": "%d ports, %d frames" % (len(ports2), ev["n"])}
        unverified = True

    if go_idx is not None:
        drops, _ = tape_markers(tape)
        end = go_idx + max(frames, 0) + sum(length for _, length in gaps) + DROP_SLACK
        begin = go_idx if open_idx is None else min(open_idx, go_idx)    # go_idx can be after an opening pause
        hit = [(i, s, nick.decode("cp932", "replace")) for i, s, nick in drops if begin <= i <= end]
        if hit:
            reasons.append("player_drop")
            details["drops"] = hit

    return {"category": "doubtful" if reasons else "good", "reasons": reasons, "details": details,
            "unverified": unverified, "flags": flags}


def heuristic_sha256():
    with open(inspect_signals.__file__, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def heuristic_is_frozen():
    return heuristic_sha256().startswith(FROZEN_SHA256_PREFIX)
