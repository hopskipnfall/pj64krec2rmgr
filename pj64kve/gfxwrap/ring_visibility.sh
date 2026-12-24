#!/bin/bash
# Is a Wine shared file mapping visible live to a Linux process?
#   ring_visibility.sh WINEPREFIX RINGTEST_EXE
set -u
export WINEPREFIX=$1 WINEARCH=win32 WINEDEBUG=-all LANG=ja_JP.UTF-8
EXE=$2; F=/dev/shm/pj64kve-ringtest.ring
python3 -I - "$F" <<'PY' &
import mmap, os, struct, sys, time
f = sys.argv[1]
size = 4096 + 16 * (4096 + 0x800000)
fd = os.open(f, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600); os.ftruncate(fd, size)
m = mmap.mmap(fd, size); m[0:4] = struct.pack("<I", 0x47524A50)
seen = set(); t0 = time.time()
while time.time() - t0 < 20:
    prod = struct.unpack_from("<I", m, 12)[0]
    w = struct.unpack_from("<I", m, 4096 + 5 * (4096 + 0x800000) + 4096 + 0x1000)[0]
    if prod: seen.add((prod, w))
    if prod >= 200: break
    time.sleep(0.002)
ok = all(w == p * 0x01010101 for p, w in seen)
print("python saw %d distinct (prod, word) pairs, last %s, consistent=%s" % (len(seen), max(seen) if seen else None, ok))
PY
PP=$!
sleep 1
wine "$EXE" "Z:${F//\//\\}"
wait $PP
rm -f "$F"; wineserver -k 2>/dev/null
