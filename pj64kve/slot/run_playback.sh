#!/bin/bash
# Run one tape through Project64KVE in a private Xvfb display, no clicks.
#   run_playback.sh SLOT_DIR TAPE [MAX_SECONDS] [SHOT_INTERVAL]
# SHOT_INTERVAL: seconds between debug screenshots (0 = off, the default).
# Output: SLOT_DIR/out/$RUN/ (autostart.log, wine.log, markers, frames/, shots/).
# With the wrapper video plugin installed (PJ64KVE_RECORD=0 turns it off) the .rmgr files land in
# SLOT/out/$RUN/rmgr/ (PJ64KVE_OUT, named <tape stem>-N.rmgr) with recorder.log, and a clean end
# also needs RECORDER_DONE there (RECORDER_ERROR = rc 2; no recorder marker within
# RECORDER_WAIT seconds, default 240, after DONE = rc 2).
# Exit code: 0 PJ64KVE_DONE (and RECORDER_DONE when recording) and nothing else
#            2 PJ64KVE_ERROR   3 TIMEOUT (MAX_SECONDS)   4 STALLED (no frame
#            progress for $STALL_SECONDS, default 120)   5 emulator exited
#            without DONE   6 Xvfb failed   7 slot busy (another run holds the
#            lock)   8 bad arguments/setup missing, or no drawing asked but not
#            confirmed by the plugin (PJ64KVE_NORENDER=1)   130/143 INT/TERM
# One emulator per slot dir: guarded by flock on SLOT/.lock.
# The frame limiter is forced on by netplay; PJ64KVE_LIMITER=on|off toggles it
# (see start_playback.md). PJ64KVE_SHOT_EVERY=N holds/screenshots every N frames.
SLOT=$(cd "${1:?SLOT_DIR}" 2>/dev/null && pwd) || { echo "bad SLOT_DIR" >&2; exit 8; }
TAPE=$(readlink -f "${2:?TAPE}")
MAX=${3:-4000}; INT=${4:-0}; RUN=${RUN:-run}; STALL=${STALL_SECONDS:-120}
[ -f "$SLOT/.setup-ok" ] && [ -f "$TAPE" ] || { echo "slot not set up or tape missing" >&2; exit 8; }

if [ "${PJ64KVE_SLOT_LOCK_HELD:-}" != "$SLOT" ]; then      # run_one.sh already holds it (and passes this)
    exec 9>"$SLOT/.lock"
    flock -n 9 || { echo "slot $SLOT is busy (another run holds the lock)" >&2; exit 7; }
fi

export WINEPREFIX=$SLOT/pfx32 WINEARCH=win32 LANG=ja_JP.UTF-8 WINEDEBUG=-all
export ALSA_CONFIG_PATH=$SLOT/asound.conf
RC=8; XP=; WP=; CP=; RING=
cleanup() {
    trap '' INT TERM
    [ -n "$CP" ] && kill "$CP" 2>/dev/null
    [ -n "$WP" ] && kill "$WP" 2>/dev/null
    wineserver -k 2>/dev/null
    [ -n "$XP" ] && kill "$XP" 2>/dev/null
    sleep 1
    [ -n "$XP" ] && kill -9 "$XP" 2>/dev/null
    [ -n "$WP" ] && kill -9 "$WP" 2>/dev/null
    [ -n "$CP" ] && kill -9 "$CP" 2>/dev/null
    [ -n "$RING" ] && rm -f "$RING"
    exit "$RC"
}
trap cleanup EXIT
trap 'RC=130; exit 130' INT
trap 'RC=143; exit 143' TERM

wineserver -k 9>&- 2>/dev/null; sleep 1       # leftovers of an earlier run in this prefix

OUT=$SLOT/out/$RUN; rm -rf "$OUT"; mkdir -p "$OUT/shots" "$OUT/frames"
cp "$TAPE" "$OUT/play.tape"          # markers are written next to the tape
REC=0
if [ "${PJ64KVE_RECORD:-1}" = 1 ] && [ -f "$SLOT/emu/Project64KVE/Plugin/PJ64KVEWrap.dll" ]; then
    REC=1
    mkdir -p "$OUT/rmgr"
    w=$OUT/rmgr; export PJ64KVE_OUT="Z:${w//\//\\}"      # a Windows path for the plugin
    n=$(basename "$TAPE"); export PJ64KVE_NAME=${n%.tape}
    # capture.py creates the shared ring the plugin fills, and writes the .rmgr files
    # named after the whole slot path: two roots on one machine both have a "slot1"
    RING=/dev/shm/pj64krec2rmgr-$(basename "$SLOT")-$(printf %s "$SLOT" | cksum | cut -d' ' -f1).ring; rm -f "$RING"
    export PJ64KVE_RING="Z:${RING//\//\\}"
    python3 -I "$(dirname "$(readlink -f "$0")")/../capture.py" --ring "$RING" --tape "$OUT/play.tape" \
        --out "$OUT/rmgr" --name "$PJ64KVE_NAME" 9>&- >"$OUT/capture.out" 2>&1 &
    CP=$!
    for i in $(seq 1 50); do [ -s "$RING" ] && break; kill -0 $CP 2>/dev/null || break; sleep 0.2; done
    if [ ! -s "$RING" ] || ! kill -0 $CP 2>/dev/null; then echo "capture.py failed to start" >&2; cat "$OUT/capture.out" >&2; RC=2; exit 2; fi
else
    unset PJ64KVE_OUT PJ64KVE_NAME PJ64KVE_RING
fi
export PJ64KVE_TAPE=$OUT/play.tape PJ64KVE_AUTOSTART=${PJ64KVE_AUTOSTART:-1}

# Free display chosen by Xvfb itself.
Xvfb -displayfd 5 -screen 0 1280x1024x24 -nolisten tcp 5>"$OUT/display" 9>&- >"$OUT/xvfb.log" 2>&1 &
XP=$!
for i in $(seq 1 50); do
    [ -s "$OUT/display" ] && break
    kill -0 $XP 2>/dev/null || break
    sleep 0.2
done
D=$(head -1 "$OUT/display" 2>/dev/null)
if [ -z "$D" ] || ! kill -0 $XP 2>/dev/null; then echo "Xvfb failed" >&2; RC=6; exit 6; fi
export DISPLAY=:$D
echo "display $DISPLAY" >> "$OUT/xvfb.log"

cd "$SLOT/emu/Project64KVE" || { RC=8; exit 8; }
wine Project64KVE_laa.exe 9>&- >"$OUT/wine.log" 2>&1 &
WP=$!
T0=$(date +%s); echo "$T0" > "$OUT/t0"
next=0; chk=0; confirmed=0
shot() { import -window root -crop 640x540+322+300 -quality ${2:-60} "$1" 2>/dev/null; }
while :; do
    now=$(date +%s); t=$(( now - T0 ))
    if [ "$INT" -gt 0 ] && [ $now -ge $next ]; then
        shot "$OUT/shots/$(printf t%05d $t).jpg"; next=$((now + INT))
    fi
    for g in "$OUT"/gate_*; do        # frame gates (PJ64KVE_SHOT_EVERY=N)
        [ -e "$g" ] || continue
        case "$g" in *.done) continue;; esac
        [ -e "$g.done" ] && continue
        shot "$OUT/frames/$(basename "$g").png" 95
        touch "$g.done"
    done
    # not drawing was asked for: stop at once unless the plugin says it is doing that (a stale DLL draws).
    # Checked once: the plugin has written its mode before it logs "RDRAM attached".
    if [ $REC = 1 ] && [ "${PJ64KVE_NORENDER:-0}" = 1 ] && [ $confirmed = 0 ] \
            && grep -q "RDRAM attached" "$OUT/rmgr/recorder.log" 2>/dev/null; then
        if grep -q "^mode=norender " "$OUT/rmgr/RENDER_MODE" 2>/dev/null; then
            confirmed=1
        else
            echo "NO-DRAWING NOT CONFIRMED by the video plugin: rebuild PJ64KVEWrap.dll (make -C pj64kve/gfxwrap dll)" \
                | tee "$OUT/rmgr/RECORDER_ERROR"
            RC=8; break
        fi
    fi
    if [ $REC = 1 ] && [ -e "$OUT/rmgr/RECORDER_ERROR" ]; then RC=2; break; fi
    if [ $REC = 1 ] && ! kill -0 $CP 2>/dev/null && [ ! -e "$OUT/rmgr/RECORDER_DONE" ]; then
        echo "capture.py exited without a marker" > "$OUT/rmgr/RECORDER_ERROR"; RC=2; break
    fi
    if [ -e "$OUT/PJ64KVE_DONE" ]; then
        date +%s.%N > "$OUT/done_time"
        if [ -e "$OUT/PJ64KVE_ERROR" ]; then RC=2; else RC=0; fi
        if [ $REC = 1 ] && [ $RC = 0 ]; then       # the recorder finishes the last match after the tape ends
            for i in $(seq 1 $(( ${RECORDER_WAIT:-240} * 5 ))); do
                [ -e "$OUT/rmgr/RECORDER_DONE" ] && break
                [ -e "$OUT/rmgr/RECORDER_ERROR" ] && break
                sleep 0.2
            done
            if [ -e "$OUT/rmgr/RECORDER_ERROR" ] || [ ! -e "$OUT/rmgr/RECORDER_DONE" ]; then RC=2; fi
        fi
        [ "$INT" -gt 0 ] && { sleep 3; shot "$OUT/shots/final.jpg"; }
        break
    fi
    if [ -e "$OUT/PJ64KVE_ERROR" ]; then RC=2; break; fi
    if ! kill -0 $WP 2>/dev/null; then
        echo "emulator exited without DONE" > "$OUT/EXITED"; RC=5; break
    fi
    if [ $t -ge $MAX ]; then echo "no DONE within ${MAX}s" > "$OUT/TIMEOUT"; RC=3; break; fi
    if [ $now -ge $chk ]; then       # stall watchdog: autostart.log is written whenever frames advance
        chk=$((now + 5))
        m=$(stat -c %Y "$OUT/autostart.log" 2>/dev/null || echo "$T0")
        if [ $((now - m)) -ge "$STALL" ] && [ $t -ge "$STALL" ]; then
            echo "no frame progress for $((now - m))s (last log update $(date -d @$m +%T))" > "$OUT/STALLED"; RC=4; break
        fi
    fi
    sleep 0.2
done
echo "result rc=$RC: $({ ls "$OUT"; ls "$OUT/rmgr" 2>/dev/null; } | grep -E '^(PJ64KVE_|RECORDER_|TIMEOUT|STALLED|EXITED)' | tr '\n' ' ')"
exit $RC
