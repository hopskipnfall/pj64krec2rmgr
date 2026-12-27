#!/bin/bash
# One krec's playback on one slot, as one job (runs on the machine with the emulator).
#   run_one.sh SLOT_DIR TAPE RUN CF MAX_SECONDS
# Sets up (or refreshes) the slot for the tape's ROM, sets that ROM's database counter factor, starts from a fresh save
# file, plays the tape through run_playback.sh (limiter on, no screenshots), then writes
# SLOT/out/RUN/slot_info.json and, when the job runs under a lease tool that sets LEASE_BIN and
# LEASE_ID, yield_rc ("$LEASE_BIN should-yield $LEASE_ID", 10 = a release was asked).
# Exit code: run_playback.sh's (0 DONE, 2 ERROR, 3 TIMEOUT, 4 STALLED, 5 exited, 6 Xvfb, 7 busy, 8 setup).
SLOT=${1:?SLOT_DIR}; TAPE=${2:?TAPE}; RUN=${3:?RUN}; CF=${4:?CF}; MAX=${5:?MAX_SECONDS}
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$SLOT"
SLOT=$(cd "$SLOT" && pwd)
# The slot lock first, held on fd 9 through setup and playback (run_playback.sh sees
# PJ64KVE_SLOT_LOCK_HELD and does not take it again). A held lock means another run owns the slot:
# leave at once, with the "busy" code, before touching anything (pid file, markers, CF, saves).
# Every child gets fd 9 closed (9>&-), or a Wine process outliving the run would keep the lock.
exec 9>"$SLOT/.lock"
flock -n 9 || { echo "slot $SLOT is busy (another run holds the lock)" >&2; exit 7; }
export PJ64KVE_SLOT_LOCK_HELD=$SLOT
mkdir -p "$SLOT/in"
CHILD=
# TERM/INT (the launcher's stop after a timeout): pass it to the running child (run_playback.sh traps it and
# kills this slot's wine/Xvfb/capture.py), wait for it to finish, then leave. Only this job's own child.
on_term() {
    trap '' TERM INT
    [ -n "$CHILD" ] && kill -TERM "$CHILD" 2>/dev/null
    [ -n "$CHILD" ] && wait "$CHILD" 2>/dev/null
    [ "$(cat "$SLOT/run_one.pid" 2>/dev/null)" = "$$" ] && rm -f "$SLOT/run_one.pid"
    echo "run_one stopped by signal"
    exit 143
}
trap on_term TERM INT
# run a command as a child we can signal, and return its status
run() {
    "$@" 9>&- &
    CHILD=$!
    wait "$CHILD"
    local rc=$?
    CHILD=
    return $rc
}
# the launcher waits for this marker: the playback time limit counts from here, not from the queue
echo $$ > "$SLOT/run_one.pid"
: > "$SLOT/in/$RUN.started"
# Always (it is idempotent): creates a new slot, and refreshes the stand-in client, the wrapper
# plugin and the registry values from the current build, so a slot set up before the wrapper existed
# is brought up to date.
run "$HERE/setup_slot.sh" "$SLOT" "$TAPE" || { echo "slot setup failed" >&2; exit 8; }
EMU=$SLOT/emu/Project64KVE
run python3 "$HERE/set_cf.py" "$EMU/Project64.rdb" "$CF" "$TAPE" || exit 8
run python3 "$HERE/code_table.py" "$EMU/Project64KVE_laa.exe" || exit 8
rm -f "$EMU"/Save/*.sra "$EMU"/Save/*.mpk 2>/dev/null
export RUN
run "$HERE/run_playback.sh" "$SLOT" "$TAPE" "$MAX" 0
RC=$?
OUT=$SLOT/out/$RUN
mkdir -p "$OUT"
run python3 "$HERE/slot_info.py" "$SLOT" "$TAPE" > "$OUT/slot_info.json" 2>"$OUT/slot_info.err"
if [ -n "$LEASE_BIN" ] && [ -n "$LEASE_ID" ]; then
    run "$LEASE_BIN" should-yield "$LEASE_ID" >"$OUT/yield_out" 2>&1
    echo $? > "$OUT/yield_rc"
elif [ -n "$PJ64KVE_EXPECT_LEASE" ]; then
    echo "WARNING: a lease command is configured but LEASE_BIN/LEASE_ID are not set in the job:" \
         "requests to yield the machine are IGNORED. Set them in the lease command (see README.md)."
fi
[ "$(cat "$SLOT/run_one.pid" 2>/dev/null)" = "$$" ] && rm -f "$SLOT/run_one.pid"
echo "run_one rc=$RC"
exit $RC
