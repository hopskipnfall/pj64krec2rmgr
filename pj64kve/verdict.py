"""The "doubtful" rules of the PJ64KVE converter.

classify_match(rmgr_path, tape, match_index) -> {"category": "good"|"doubtful"|"skipped",
"reasons": [codes], "details": {...}}

A match is doubtful, never silently passed, when any of these holds:
  length_mismatch        its length differs from the krec-derived estimate by more than
                         LENGTH_MISMATCH_LIMIT frames, unless the START test clears it
  no_results_screen      it did not reach a results screen (MatchEnd reason is not "normal")
  abnormal_playback_end  the emulator run ended abnormally (timeout, stall, error marker)
  failed_reads           the recorder reported a memory-read failure (bad RDRAM layout)
  desync_heuristic       the frozen inspect_signals heuristic calls it desync
  player_drop            a drop record sits inside the match's stretch of the tape
  invalid_settings       the match's settings are impossible for the game (a stage id that is not a
                         stage, a seated character that cannot be picked): the recorder read memory
                         that is not a match (seen once: stage 64, all characters 0)
  go_not_aligned         the match's start could not be located on the tape, so its length
                         could not be checked (a flag, not a pass)
A match with a CPU-controlled seat is "skipped". The result also carries "unverified": True when the
frozen heuristic could not judge the match (not a 2-player match, or under 30 s): its category is not
changed, but nobody checked it for desync.

The match's position on the tape comes from its own recorded inputs: the controller words
the recorder read from game memory are found again in the tape's values (the same index the
stand-in client served them at), searching from the time the recorder opened the match (the
file's recordedAt carries the tape frame, see capture.py build_meta).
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
LENGTH_MISMATCH_LIMIT = 600      # 10 s
MIN_HEURISTIC_FRAMES = 1800      # 30 s: the heuristic was validated on 1v1 matches at least this long
FROZEN_SHA256_PREFIX = "e7b39e88"
ALIGN_BACK = 120          # frames before the recorded open index to start the search
ALIGN_FORWARD = 3000      # ... and how far after it (the countdown is several hundred)
ALIGN_WINDOW = 1200       # match frames compared
ALIGN_MIN_ACTIVE = 40     # non-neutral frames needed for an unambiguous alignment (a match this short
                          # has nothing to align and nothing to length-check: it is flagged anyway)
DROP_SLACK = 60


def tape_words(tape):
    """One list of per-port controller words per tape value (zero-length values are all-zero rows),
    in the layout the mupen archive used (buttons<<16 | stickX<<8 | stickY; cheat-sync blocks
    read as no buttons)."""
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


def invalid_settings(settings, slot_types):
    """Why a match's settings cannot be a match of the supported ROMs, or None. settings: the rmgr settings dict."""
    if not settings:
        return None
    stage = settings.get("stage")
    if stage is not None and stage not in rmgr.VANILLA_STAGES:
        return "stage %s" % stage
    chars = settings.get("characters") or []
    for i, c in enumerate(chars[:4]):
        if c is not None and i < len(slot_types) and slot_types[i] != 2 and c not in rmgr.VANILLA_PLAYABLE:
            return "character %s in port %d" % (c, i + 1)
    return None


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
    bad = invalid_settings(m.settings, m.slot_types)
    if bad:
        reasons.append("invalid_settings")
        details["invalid_settings"] = bad

    if rows is None:
        rows = tape_words(tape)
    open_idx = open_index(m, tape)
    details["open_idx"] = open_idx
    if go_idx is None:
        go_idx, why = align_go(rows, m, open_idx)
        details["go_basis"] = why
    else:
        details["go_basis"] = "given"
    details["go_idx"] = go_idx

    # length against the krec estimate
    if go_idx is None:
        reasons.append("go_not_aligned")
    else:
        profile = roms.profile_for_game(tape.game_name)
        hold = {"start_hold": profile.start_hold} if profile and profile.start_hold > 1 else {}
        expected, mode = check.estimate_match_length(rows, tape.num_players, go_idx, **hold)
        details["expected_frames"] = expected
        details["expected_mode"] = mode
        if expected is not None:
            ld = frames - expected
            details["length_diff"] = ld
            if abs(ld) > LENGTH_MISMATCH_LIMIT:
                burst = None
                if ld < 0:
                    burst = check.start_burst_after_end(rows, tape.num_players, go_idx, frames, expected, **hold)
                if burst is not None:
                    details["length_recheck"] = {"result": "cleared", "start_burst_frame": burst}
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
        if res["verdict"] != "good":
            reasons.append("desync_heuristic")
    else:
        details["heuristic"] = {"verdict": "unverified",
                                "why": "%d ports, %d frames" % (len(ports2), ev["n"])}
        unverified = True

    if go_idx is not None:
        drops, _ = tape_markers(tape)
        end = go_idx + max(frames, 0) + DROP_SLACK
        hit = [(i, s, nick.decode("cp932", "replace")) for i, s, nick in drops if go_idx <= i <= end]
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
