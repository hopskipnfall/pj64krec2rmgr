#!/bin/bash
# Build a ready-to-run Project64KVE folder and 32-bit Wine prefix for one slot.
# Runs on the machine with the emulator.  Idempotent: re-running refreshes the stub DLL and
# registry values (ROM directory) but never discards the prefix or emulator copy.
#
#   setup_slot.sh SLOT_DIR [TAPE]
#
# With a TAPE, the ROM of the tape's game is checked by its header and copied from the template if
# the slot does not have it. Exit 8 when it is missing or wrong (nothing is removed then).
#
# Env:  TEMPLATE  the prepared emulator + prefix to copy (default ~/pj64krec2rmgr-template; never
#                 modified; see README.md)
#       STUB_DLL  stand-in kailleraclient.dll (default ../stub/build/kailleraclient.dll)
#       WRAP_DLL  wrapper video plugin (default ../gfxwrap/build/PJ64KVEWrap.dll); installed in
#                 Plugin/ and selected as the video plugin, the originally selected plugin
#                 becomes its forward target (Plugin/PJ64KVEWrap.fwd)
set -euo pipefail
SLOT=${1:?usage: setup_slot.sh SLOT_DIR [TAPE]}
TAPE=${2:-}
HERE=$(cd "$(dirname "$0")" && pwd)
TEMPLATE=${TEMPLATE:-$HOME/pj64krec2rmgr-template}
STUB_DLL=${STUB_DLL:-$HERE/../stub/build/kailleraclient.dll}
WRAP_DLL=${WRAP_DLL:-$HERE/../gfxwrap/build/PJ64KVEWrap.dll}
mkdir -p "$SLOT"; SLOT=$(cd "$SLOT" && pwd)
EMU=$SLOT/emu/Project64KVE
PFX=$SLOT/pfx32
[ -f "$STUB_DLL" ] || { echo "missing stub DLL: $STUB_DLL" >&2; exit 1; }
[ -f "$WRAP_DLL" ] || { echo "missing wrapper plugin: $WRAP_DLL (make -C gfxwrap dll)" >&2; exit 1; }
[ -d "$TEMPLATE/pfx32" ] && [ -d "$TEMPLATE/emu/Project64KVE" ] || { echo "bad TEMPLATE $TEMPLATE" >&2; exit 1; }

# The tape's ROM, looked at before anything is removed: a slot is never wiped for a ROM that is
# missing or wrong. A slot to be (re)built gets the template's.
ROM= ; COPY_ROM=0
if [ -n "$TAPE" ]; then
    ROM=$(python3 -I "$HERE/../roms.py" rom-file "$TAPE") || exit 8
    DEFAULT_ROM=$(python3 -I "$HERE/../roms.py" default-rom-file)
    ROMS=drive_c/icons/Project64k/rom
    SRC=$TEMPLATE/pfx32/$ROMS/$ROM
    if [ -f "$SLOT/.setup-ok" ] && [ -f "$PFX/$ROMS/$ROM" ]; then
        SRC=$PFX/$ROMS/$ROM
    elif [ -f "$SRC" ]; then
        COPY_ROM=1
    elif [ "$ROM" = "$DEFAULT_ROM" ] && ls "$TEMPLATE"/pfx32/$ROMS/*.z64 >/dev/null 2>&1; then
        SRC=        # J under a file name of its own: the emulator finds it by its header
    else
        echo "setup: ROM missing in the template: $SRC" >&2; exit 8
    fi
    if [ -n "$SRC" ]; then
        python3 -I "$HERE/../roms.py" check-rom "$TAPE" "$SRC" || exit 8
    fi
fi

mkdir -p "$SLOT/out"
# Interrupted earlier setup (no stamp): throw away the half-built parts, rebuild.
if [ ! -f "$SLOT/.setup-ok" ]; then
    WINEPREFIX=$PFX wineserver -k 2>/dev/null || true
    rm -rf "$SLOT/emu" "$PFX"
fi
mkdir -p "$SLOT/emu"
rm -f "$SLOT/.setup-ok"
# Emulator folder (no krecs, no saves, no stale mempaks).
if [ ! -f "$EMU/Project64KVE_laa.exe" ]; then
    rsync -a --exclude records --exclude Save --exclude '*.mpk' --exclude '*.sra' \
        "$TEMPLATE/emu/Project64KVE/" "$EMU/"
    mkdir -p "$EMU/records" "$EMU/Save"
fi
# Wine prefix (fonts, plugin choices, ROM at the cache path).
if [ ! -f "$PFX/system.reg" ]; then
    cp -a "$TEMPLATE/pfx32" "$PFX"
fi
# A slot made before the template had the tape's ROM gets it now.
if [ $COPY_ROM = 1 ] && [ ! -f "$PFX/$ROMS/$ROM" ]; then
    mkdir -p "$PFX/$ROMS"
    cp "$TEMPLATE/pfx32/$ROMS/$ROM" "$PFX/$ROMS/$ROM.tmp"
    rm -f "$EMU/Project64.cache"            # before the ROM appears: a kill cannot leave a stale list
    mv "$PFX/$ROMS/$ROM.tmp" "$PFX/$ROMS/$ROM"
fi
# The emulator only knows the ROMs in Project64.cache and does not rescan: without the file it
# lists the ROM folder again. (set_cf.py drops it too when it adds a database section.)
if [ -n "$ROM" ] && [ "$ROM" != "$DEFAULT_ROM" ] && [ -f "$EMU/Project64.cache" ] \
        && ! grep -qaF -- "$ROM" "$EMU/Project64.cache"; then
    rm -f "$EMU/Project64.cache"
fi
# Null audio: a slot-local ALSA config, used via ALSA_CONFIG_PATH by run_playback.sh.
printf 'pcm.!default { type null }\nctl.!default { type null }\n' > "$SLOT/asound.conf"

# Stub in place of kailleraclient.dll; original kept beside it.
[ -f "$EMU/kailleraclient.orig.dll" ] || cp "$EMU/kailleraclient.dll" "$EMU/kailleraclient.orig.dll"
cp -f "$STUB_DLL" "$EMU/kailleraclient.dll"

# Rewrite the template's emulator path in the registry to this slot's (Wine writes it as Z:\\a\\b).
winre() { echo "$1" | sed 's#/#\\\\\\\\#g'; }    # /a/b -> \\\\a\\\\b, as sed pattern and replacement
for f in user.reg system.reg; do
    sed -i "s#Z:$(winre "$(cd "$TEMPLATE/emu/Project64KVE" && pwd)")#Z:$(winre "$EMU")#g" "$PFX/$f"
done
export WINEPREFIX=$PFX WINEARCH=win32 WINEDEBUG=-all LANG=ja_JP.UTF-8
cat > "$SLOT/set.reg" <<REG
REGEDIT4

[HKEY_CURRENT_USER\\Software\\N64 Emulation\\Project64KVE 0.13 Core 1.4      ]
"Rom Directory"="C:\\\\icons\\\\Project64k\\\\rom\\\\"
REG
# The wrapper replaces the selected video plugin; remember the original as its forward target.
GKEY='HKCU\Software\N64 Emulation\Project64KVE 0.13 Core 1.4      \Dll'
cur=$(wine reg query "$GKEY" /v 'Graphics Dll' 2>/dev/null | tr -d '\r' | sed -n 's/.*Graphics Dll *REG_SZ *//p' | head -1)
wineserver -w 2>/dev/null || true
if [ "$cur" != "PJ64KVEWrap.dll" ]; then
    [ -f "$EMU/Plugin/$cur" ] || { echo "setup: selected video plugin '$cur' not found in Plugin/" >&2; exit 1; }
    echo "$cur" > "$EMU/Plugin/PJ64KVEWrap.fwd"
fi
[ -s "$EMU/Plugin/PJ64KVEWrap.fwd" ] || { echo "setup: no forward target recorded" >&2; exit 1; }
cp -f "$WRAP_DLL" "$EMU/Plugin/PJ64KVEWrap.dll"
cat >> "$SLOT/set.reg" <<REG

[HKEY_CURRENT_USER\\Software\\N64 Emulation\\Project64KVE 0.13 Core 1.4      \\Dll]
"Graphics Dll"="PJ64KVEWrap.dll"
REG
wine regedit "$SLOT/set.reg" >/dev/null 2>&1 || { echo "setup: wine regedit failed" >&2; exit 1; }
wineserver -w 2>/dev/null || true
# Verify instead of trusting.
q=$(wine reg query 'HKCU\Software\N64 Emulation\Project64KVE 0.13 Core 1.4      ' /v 'Rom Directory' 2>&1) || true
wineserver -w 2>/dev/null || true
case "$q" in *icons*Project64k*rom*) ;; *) echo "setup: Rom Directory not set in registry: $q" >&2; exit 1;; esac
q=$(wine reg query "$GKEY" /v 'Graphics Dll' 2>&1) || true
wineserver -w 2>/dev/null || true
case "$q" in *PJ64KVEWrap.dll*) ;; *) echo "setup: video plugin not set in registry: $q" >&2; exit 1;; esac
cmp -s "$WRAP_DLL" "$EMU/Plugin/PJ64KVEWrap.dll" || { echo "setup: wrapper plugin not installed" >&2; exit 1; }
ls "$PFX"/drive_c/icons/Project64k/rom/*.z64 >/dev/null 2>&1 || { echo "setup: ROM missing in the new prefix" >&2; exit 1; }
cmp -s "$STUB_DLL" "$EMU/kailleraclient.dll" || { echo "setup: stub not installed" >&2; exit 1; }
touch "$SLOT/.setup-ok"
echo "slot ready: $SLOT"
