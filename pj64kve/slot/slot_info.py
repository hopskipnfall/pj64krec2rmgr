#!/usr/bin/env python3
"""What this slot ran with, as JSON on stdout (for sidecar.json). Runs on the machine with the emulator.

  slot_info.py SLOT_DIR

Reads: emulator exe, stand-in kaillera client, wrapper plugin and its forward target, ROM
database counter factor, selected plugins (registry), the save file after the run, Wine version.
"""
import hashlib
import json
import os
import re
import subprocess
import sys


def sha(path):
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def main(slot):
    emu = os.path.join(slot, "emu", "Project64KVE")
    env = dict(os.environ, WINEPREFIX=os.path.join(slot, "pfx32"), WINEARCH="win32",
               WINEDEBUG="-all", LANG="ja_JP.UTF-8")

    def run(*cmd):
        try:
            return subprocess.run(cmd, env=env, capture_output=True, timeout=120).stdout.decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            return "error: %s" % e

    key = r"HKCU\Software\N64 Emulation\Project64KVE 0.13 Core 1.4      \Dll"
    reg = run("wine", "reg", "query", key).replace("\r", "")
    plugins = {}
    for name, val in re.findall(r"^\s+(\S[^\n]*?)\s+REG_SZ\s+(.*)$", reg, re.M):
        plugins[name.strip()] = val.strip()
    cf = None
    try:
        data = open(os.path.join(emu, "Project64.rdb"), "rb").read()
        i = data.find(b"[67D20729-F696774C-C:4A]")
        m = re.search(rb"(?m)^Counter Factor=(\d+)", data[i:])
        cf = int(m.group(1)) if i >= 0 and m else None
    except OSError:
        pass
    fwd = None
    try:
        fwd = open(os.path.join(emu, "Plugin", "PJ64KVEWrap.fwd")).read().strip()
    except OSError:
        pass
    plug_dir = os.path.join(emu, "Plugin")
    info = {
        "emulator": {"exe": "Project64KVE_laa.exe", "sha256": sha(os.path.join(emu, "Project64KVE_laa.exe")),
                     "original_sha256": sha(os.path.join(emu, "Project64KVE.exe")),
                     "name": "Project64KVE v0.13 (Project64k with Kaillera support)"},
        "plugins": {"registry": plugins, "wrapper": "PJ64KVEWrap.dll", "forward_target": fwd,
                    "sha256": {n: sha(os.path.join(plug_dir, n)) for n in sorted(os.listdir(plug_dir))
                               if n.lower().endswith(".dll")} if os.path.isdir(plug_dir) else {}},
        "stub_client": {"sha256": sha(os.path.join(emu, "kailleraclient.dll")),
                        "original_sha256": sha(os.path.join(emu, "kailleraclient.orig.dll"))},
        "rom": {"sha256": sha(os.path.join(slot, "pfx32", "drive_c", "icons", "Project64k", "rom",
                                           "Nintendo All-Star! Dairantou Smash Brothers (J) [!].z64"))},
        "rom_database_counter_factor": cf,
        "save_file": {"name": "Kaillera.sra", "sha256_after_run": sha(os.path.join(emu, "Save", "Kaillera.sra")),
                      "start_state": "deleted before the run (the emulator starts from a fresh save)"},
        "wine": run("wine", "--version").strip(),
        "host": os.uname().nodename,
    }
    print(json.dumps(info, indent=2, sort_keys=True))


if __name__ == "__main__":
    main(os.path.abspath(sys.argv[1]))
