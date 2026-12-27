"""How much of the gameplay on a tape no recorded match covers.

A wrong counter factor desyncs the replay, often so early that later matches are never recorded at
all. The tape does not depend on the counter factor, so the players' own inputs still show that
those matches were played: seconds in which two or more ports keep changing their input, outside
every recorded match.

Constants were chosen on the first batch's 280 multiplayer sessions with matches and 29 multiplayer
sessions without (run_krec.cf_assess holds the rule and its evidence)."""
FPS = 60
CHANGES_PER_SECOND = 4      # a port is active in a second with this many input changes
ACTIVE_PORTS = 2
WINDOW, WINDOW_ACTIVE = 10, 7   # a second is gameplay if 7 of the 10 seconds around it are active
GAP = 10                    # gameplay seconds closer than this belong to one stretch
MIN_STRETCH = 30            # shorter stretches are menus, not a match
MARGIN = 10                 # seconds around a recorded match that count as its own
OVERRUN = 60 * FPS          # a recorded length this far beyond the krec's estimate is a runaway match


def active_seconds(rows, num_players):
    """rows: per tape frame, one input word per port (verdict.tape_words) -> [bool per second]."""
    n = len(rows)
    changes = [[0] * ((n + FPS - 1) // FPS) for _ in range(num_players)]
    for p in range(num_players):
        prev, c = 0, changes[p]
        for i, r in enumerate(rows):
            if r[p] != prev:
                c[i // FPS] += 1
                prev = r[p]
    return [sum(c[s] >= CHANGES_PER_SECOND for c in changes) >= ACTIVE_PORTS for s in range((n + FPS - 1) // FPS)]


def stretches(active):
    """[(first second, end second)] of gameplay."""
    n = len(active)
    total = [0]
    for a in active:
        total.append(total[-1] + a)
    half = WINDOW // 2
    out, start, last = [], None, None
    for i in range(n):
        if not (active[i] and total[min(n, i + half + 1)] - total[max(0, i - half)] >= WINDOW_ACTIVE):
            continue
        if start is None:
            start = i
        elif i - last > GAP:
            out.append((start, last + 1))
            start = i
        last = i
    if start is not None:
        out.append((start, last + 1))
    return [(a, b) for a, b in out if b - a >= MIN_STRETCH]


def measure(rows, num_players, matches):
    """matches: krec.json's match entries (open_idx, go_idx, frames, expected_frames, pauses, length_recheck).
    -> {"gameplay_s", "uncovered_s", "uncovered": [seconds of each uncovered piece of MIN_STRETCH or more]}."""
    found = stretches(active_seconds(rows, num_players)) if num_players >= ACTIVE_PORTS else []
    covered = set()
    for m in matches:
        opened = m.get("open_idx") if m.get("open_idx") is not None else m.get("go_idx")
        if opened is None:
            continue
        go = m.get("go_idx") if m.get("go_idx") is not None else opened
        length, expected = m.get("frames") or 0, m.get("expected_frames") or 0
        if m.get("go_idx") is not None and expected and length - expected > OVERRUN \
                and not m.get("length_recheck"):      # (a cleared length is the match's real one)
            length = expected       # a desynced match that runs on would hide the ones that never showed up
        end = go + max(length, expected) + sum(
            n for at, n in m.get("pauses") or () if at < max(length, expected))
        covered.update(range(max(0, opened // FPS - MARGIN), end // FPS + MARGIN))
    pieces = []
    for a, b in found:
        run = 0
        for s in range(a, b + 1):
            if s < b and s not in covered:
                run += 1
            else:
                if run >= MIN_STRETCH:
                    pieces.append(run)
                run = 0
    return {"gameplay_s": sum(b - a for a, b in found), "uncovered_s": sum(pieces), "uncovered": pieces}
