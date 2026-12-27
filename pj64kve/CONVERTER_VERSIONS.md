# Converter versions (header `clientName`, sidecar `converter_version`)

The `.rmgr` files carry `clientName` "PJ64KVE converter N" (`capture.py` `CONVERTER_VERSION`); the run
sidecars carry `converter_version` "pj64kve-N" (`run_krec.py`).

The number did not change when NA, 19XXTE 1.6 and Smash Remix 1.5.2 and 2.0.0 were added: what is recorded of
the other games is the same, and the `.rmgr` `goodName` (and the sidecar's `rom`) say which game a file is from.
Files written since Smash Remix was added also declare the `RomPatch` event (0x10) and never contain one, which
means "played on the ROM as it is". Earlier files do not declare it; theirs was not patched either.

## Version 1 (`PJ64KVE converter 1`)

Written before the Python recorder followed the full smash64 familyVersion 7 spec. Compared with version 2
these files lack:

- **Countdown frames.** Recording started at GO, so there are no negative-frame `InputFrame`/`StateFrame`/
  `RngSeed`/`ItemUpdate`/`StageHazardUpdate` events, and a match that ended before GO has `finalFrame` 0
  instead of -1. Absence means "not recorded".
- **`PauseFrame` (0x0D) events.** 0x0D is declared in `EventPayloads` but never written, so a version 1 file
  with no PauseFrame events does **not** mean the match had no pauses: pauses were not recorded. (Version 2
  writes them, so in a version 2 file no events does mean no pauses.)
- **Handicap and CPU level on the first match after boot.** `portHandicap`/`portCpuLevel` were read from
  the spawned fighter (0 for the first match after the game booted) instead of the per-port slot struct.
- **A reliable `MatchResult` when the tape ended mid-match.** The final stocks were read from a ring slot the
  emulator had since overwritten (e.g. `[0,0,0,32]` beside a last StateFrame with `[-1,3,-1,3]`). Version 2
  takes them from the last frame fed. (The repair tool for version 1 files is not included here.)
- Also: gfx/rsp plugin ids had a ".dll" extension; `sceneSeedValid` needed the seed within 256 draws (spec:
  65535) and the scene seed fields were zeroed when it was not; a match opened directly at status 1 lost its
  first frame; status 7 with the reset flag was not treated as an end.

## Version 2 (`PJ64KVE converter 2`)

Follows the smash64 familyVersion 7 recorder (countdown, PauseFrame, slot handicap and CPU level, status 7
reset, scene seed rules). SaveData (0x0E) is declared but not written ("not recorded": the real save bytes
PJ64k had are unknown). Verified byte for byte against the C++ recorder in `rmgr-resim/test_cpp_parity.py`.
