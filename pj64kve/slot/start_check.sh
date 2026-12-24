#!/bin/bash
# Cold-start the emulator N times (default 10), 25 s each; pass only if every
# run logs "OK ... (attempts=K)" and serves >= 300 frames.
#   start_check.sh SLOT_DIR TAPE [N]
SLOT=$1; TAPE=$2; N=${3:-10}; H=$(dirname "$(readlink -f "$0")"); ok=0
for i in $(seq 1 "$N"); do
    RUN=start$i "$H/run_playback.sh" "$SLOT" "$TAPE" 25 0 >/dev/null 2>&1
    L=$SLOT/out/start$i/autostart.log
    a=$(grep -o 'OK kailleraSelectServerDialog reached (attempts=[0-9]*)' "$L" | grep -o '[0-9]*)' | tr -d ')')
    f=$(grep -o 'frames [0-9]*' "$L" | tail -1 | cut -d' ' -f2)
    if [ -n "$a" ] && [ "${f:-0}" -ge 300 ]; then r=PASS; ok=$((ok+1)); else r=FAIL; fi
    echo "start $i: $r attempts=${a:-none} frames_at_25s=${f:-0}"
done
echo "RESULT $ok/$N"
