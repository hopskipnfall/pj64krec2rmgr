#!/bin/bash
# Stress test of the RENDER_MODE writer under Wine (no emulator): every read made while the file is
# rewritten must see one whole line.
#   modetest.sh WINEPREFIX MODETEST_EXE [WRITES]
export WINEPREFIX=$1 WINEDEBUG=-all
EXE=$2; N=${3:-20000}
D=$(mktemp -d); F=$D/RENDER_MODE
echo "mode=norender skipped=0 forwarded=0" > "$F"
wine "$EXE" "Z:${F//\//\\}" "$N" > "$D/writer.out" &
W=$!
reads=0; bad=0
while kill -0 $W 2>/dev/null; do
    line=; IFS= read -r line < "$F" 2>/dev/null
    reads=$((reads + 1))
    [[ $line =~ ^mode=norender\ skipped=[0-9]+\ forwarded=0$ ]] || bad=$((bad + 1))
done
wait $W; rc=$?
echo "$(tr -d '\r' < "$D/writer.out") reads=$reads bad_reads=$bad"
rm -rf "$D"
[ $rc = 0 ] && [ $bad = 0 ]
