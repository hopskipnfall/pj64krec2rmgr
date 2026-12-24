#!/bin/bash
# Failure-path tests for run_playback.sh (starts the emulator).
#   test_runner.sh SLOT_DIR GOOD_TAPE
# Uses SLOT_DIR's ROM folder (restored afterwards), so use a throwaway slot.
SLOT=$(cd "$1" && pwd); TAPE=$2; H=$(dirname "$(readlink -f "$0")"); RUNNER=$H/run_playback.sh
ROMD=$SLOT/pfx32/drive_c/icons/Project64k/rom
procs() { for d in /proc/[0-9]*; do { tr "\0" "\n" < $d/environ; } 2>/dev/null | grep -qx "WINEPREFIX=$SLOT/pfx32" && echo "${d#/proc/} $(tr "\0" " " < $d/cmdline | cut -c1-60)"; done | grep -v -E "^$$ |test_runner|run_playback"; }
echo "== 1 empty ROM list -> expect rc 2 quickly"
mkdir -p "$SLOT/romhold"; mv "$ROMD"/*.z64 "$SLOT/emu/Project64KVE/Project64.cache" "$SLOT/romhold/"   # list comes from the ROM dir plus the cache
s=$(date +%s); PJ64KVE_AUTOSTART_WAIT=10 RUN=t1 "$RUNNER" "$SLOT" "$TAPE" 300 0; echo "rc=$? after $(( $(date +%s)-s ))s"; cat "$SLOT/out/t1/PJ64KVE_ERROR"
mv "$SLOT/romhold"/*.z64 "$ROMD/"; mv "$SLOT/romhold/Project64.cache" "$SLOT/emu/Project64KVE/"
echo "== 2 corrupt tape -> expect rc 2"
head -c 5000 /dev/urandom > "$SLOT/out/garbage.tape"
s=$(date +%s); RUN=t2 "$RUNNER" "$SLOT" "$SLOT/out/garbage.tape" 300 0; echo "rc=$? after $(( $(date +%s)-s ))s"; cat "$SLOT/out/t2/PJ64KVE_ERROR"
echo "== 3 SIGTERM mid-run, and lock while running"
RUN=t3 "$RUNNER" "$SLOT" "$TAPE" 300 0 & RP=$!
sleep 35
echo "frames: $(grep -o 'frames [0-9]*' "$SLOT/out/t3/autostart.log" | tail -1)"
RUN=t3b "$RUNNER" "$SLOT" "$TAPE" 30 0; echo "second runner rc=$? (expect 7)"
echo "processes before TERM:"; procs | wc -l
kill -TERM $RP; wait $RP; echo "runner rc=$? (expect 143)"
sleep 2; echo "processes left for this slot after TERM: $(procs | wc -l)"; procs
echo "== 4 stall watchdog (STALL_SECONDS=15 with the game frozen by SIGSTOP)"
RUN=t4 STALL_SECONDS=15 "$RUNNER" "$SLOT" "$TAPE" 300 0 & RP=$!
sleep 30
EP=$(pgrep -f Project64KVE_laa.exe | while read p; do grep -q "WINEPREFIX=$SLOT" /proc/$p/environ 2>/dev/null && echo $p; done)
kill -STOP $EP; s=$(date +%s); wait $RP; echo "rc=$? after $(( $(date +%s)-s ))s (expect 4)"; cat "$SLOT/out/t4/STALLED"
sleep 2; echo "left: $(procs | wc -l)"
