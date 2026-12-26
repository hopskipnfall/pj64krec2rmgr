"""ROM profiles (roms.py) and everything that goes through them. No emulator, ROM or krec is needed.
Run: python3 pj64kve/test_roms.py"""
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
for d in (HERE, os.path.join(HERE, "slot"), os.path.join(HERE, "..", "pj64k-archive")):
    sys.path.insert(0, d)
import check  # noqa: E402
import convert  # noqa: E402
import roms  # noqa: E402
import run_batch  # noqa: E402
import run_krec  # noqa: E402
import set_cf  # noqa: E402
import sessionlist  # noqa: E402
import slot_info  # noqa: E402
import tape as tapemod  # noqa: E402
from test_convert import block, inp, make_pj64k  # noqa: E402
import test_runner  # noqa: E402

J_KREC = "Nintendo All-Star! Dairantou Smash Brothers (J)"
J_SECTION = b"[67D20729-F696774C-C:4A]"
NA_SECTION = b"[916B8B5B-780B85A4-C:45]"
TE_SECTION = b"[50BB7AAB-79719420-C:45]"
RDB = (b"; comment\r\n\r\n" + J_SECTION + b"\r\nGood Name=J\r\nCounter Factor=2\r\n\r\n"
       + NA_SECTION + b"\r\nGood Name=Super Smash Bros. (U)\r\nInternal Name=SMASH BROTHERS\r\n"
       b"RDRAM Size=4\r\nCounter Factor=2\r\nSave Type=SRAM\r\n\r\n"
       b"[NEXT]\r\nCounter Factor=2\r\n")


def krec(game):
    return make_pj64k([inp(block(), block())] * 10, game=game)


def write_tape(d, game, name="x.tape"):
    path = os.path.join(d, name)
    tapemod.write_tape(tapemod.build_tape(krec(game)), path)
    return path


def section(data, header):
    start = data.index(header)
    nxt = data.find(b"\n[", start)
    return data[start:len(data) if nxt < 0 else nxt]


class Profiles(unittest.TestCase):
    def test_lookup_by_krec_game_name(self):
        for name, key in ((J_KREC, "j"), ("Super Smash Bros. (U)", "na"), ("Super Smash Bros. (U) [!]", "na"),
                          ("19XXTE 1.6", "te16")):
            self.assertEqual(roms.profile_for_game(name).key, key, name)
            self.assertEqual(roms.profile_for_game(name.encode() + b"  ").key, key, name)
        for name in ("SmashRemix2.0.1", "", b"x", J_KREC + " [!]", " 19XXTE 1.6", "19XXTE 1.5"):
            self.assertIsNone(roms.profile_for_game(name), name)

    def test_the_table(self):
        j, na, te = (roms.PROFILES[k] for k in ("j", "na", "te16"))
        self.assertEqual((j.emulator_name, j.good_name, j.section, j.rom_file, j.addresses, j.one_shot, j.start_hold),
                         (J_KREC, J_KREC + " [!]", J_SECTION.decode(), J_KREC + " [!].z64", "JP", 0x0A2A90, 1))
        self.assertEqual((na.emulator_name, na.good_name, na.section, na.rom_file, na.addresses, na.one_shot,
                          na.start_hold),
                         ("Super Smash Bros. (U)", "Super Smash Bros. (U) [!]", NA_SECTION.decode(),
                          "Super Smash Bros. (U) [!].z64", "NA", 0x0A4AD0, 1))
        self.assertEqual((te.emulator_name, te.good_name, te.section, te.rom_file, te.addresses, te.one_shot,
                          te.start_hold, te.rdram_size),
                         ("19XXTE 1.6", "19XX TE 1.6", TE_SECTION.decode(), "19XXTE 1.6.z64", "NA", 0x0A4AD0, 31, 8))

    def test_selection(self):
        self.assertEqual(roms.parse_selection("j"), ("j",))
        self.assertEqual(roms.parse_selection("na, te16"), ("na", "te16"))
        self.assertEqual(roms.parse_selection("all"), ("j", "na", "te16"))
        for bad in ("", "remix", "j,us"):
            with self.assertRaises(ValueError):
                roms.parse_selection(bad)

    def test_cli_reads_the_profile_of_a_tape(self):
        with tempfile.TemporaryDirectory() as d:
            tape = write_tape(d, "19XXTE 1.6")
            script = os.path.join(HERE, "roms.py")

            def cli(*a):
                return subprocess.run([sys.executable, "-I", script] + list(a), capture_output=True, text=True)
            self.assertEqual(cli("key", tape).stdout, "te16\n")
            self.assertEqual(cli("rom-file", tape).stdout, "19XXTE 1.6.z64\n")
            bad = os.path.join(d, "bad")
            with open(bad, "w") as f:
                f.write("t")
            r = cli("key", bad)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("not a tape", r.stderr)


class TapeNames(unittest.TestCase):
    def test_the_tape_carries_the_emulator_name(self):
        for game, want in ((J_KREC, J_KREC), ("Super Smash Bros. (U) [!]", "Super Smash Bros. (U)"),
                           ("Super Smash Bros. (U)", "Super Smash Bros. (U)"), ("19XXTE 1.6", "19XXTE 1.6")):
            self.assertEqual(tapemod.build_tape(krec(game)).game_name, want.encode(), game)

    def test_unsupported_game_is_refused(self):
        with self.assertRaisesRegex(convert.ConvertError, "unsupported game.*SmashRemix2.0.1"):
            tapemod.build_tape(krec("SmashRemix2.0.1"))


class RomDatabase(unittest.TestCase):
    def test_te16_section_is_appended_from_na(self):
        te = roms.PROFILES["te16"]
        out = set_cf.ensure_section(RDB, te)
        self.assertTrue(out.startswith(RDB))              # nothing already there is touched
        self.assertEqual(out[len(RDB):],
                         b"\r\n" + TE_SECTION + b"\r\nGood Name=19XXTE 1.6\r\nInternal Name=19XXTE 1.6\r\n"
                         b"RDRAM Size=8\r\nCounter Factor=2\r\nSave Type=SRAM\r\n")
        self.assertEqual(set_cf.ensure_section(out, te), out)      # idempotent

    def test_keys_the_na_section_lacks_are_added_and_the_file_may_end_anywhere(self):
        data = NA_SECTION + b"\r\nGood Name=N\r\nCounter Factor=1"
        out = set_cf.ensure_section(data, roms.PROFILES["te16"])
        self.assertEqual(out, data + b"\r\n\r\n" + TE_SECTION + b"\r\nGood Name=19XXTE 1.6\r\nCounter Factor=1\r\n"
                         b"Internal Name=19XXTE 1.6\r\nRDRAM Size=8\r\n")

    def test_no_na_section_or_no_j_section_is_an_error_naming_the_rom(self):
        with self.assertRaisesRegex(SystemExit, "916B8B5B"):
            set_cf.ensure_section(b"[OTHER]\r\n", roms.PROFILES["te16"])
        with self.assertRaisesRegex(SystemExit, "67D20729"):
            set_cf.set_cf(b"[OTHER]\r\n", 1, roms.PROFILES["j"])

    def test_cf_changes_only_the_profiles_section(self):
        for key, header in (("j", J_SECTION), ("na", NA_SECTION), ("te16", TE_SECTION)):
            base = set_cf.ensure_section(RDB, roms.PROFILES["te16"])
            out = set_cf.set_cf(base, 1, roms.PROFILES[key])
            self.assertEqual(out, base.replace(section(base, header), section(base, header).replace(
                b"Counter Factor=2", b"Counter Factor=1")), key)

    def test_a_section_without_a_counter_factor_line_gets_one_for_na_only(self):
        data = NA_SECTION + b"\r\nGood Name=N\r\n\r\n[NEXT]\r\nCounter Factor=2\r\n"
        self.assertEqual(set_cf.set_cf(data, 3, roms.PROFILES["na"]),
                         NA_SECTION + b"\r\nCounter Factor=3\r\nGood Name=N\r\n\r\n[NEXT]\r\nCounter Factor=2\r\n")
        with self.assertRaisesRegex(SystemExit, "no Counter Factor"):
            set_cf.set_cf(J_SECTION + b"\r\nGood Name=J\r\n", 3, roms.PROFILES["j"])

    def test_script_appends_for_a_te16_tape_and_drops_the_rom_list_cache(self):
        with tempfile.TemporaryDirectory() as d:
            rdb, cache = os.path.join(d, "Project64.rdb"), os.path.join(d, "Project64.cache")
            for path, data in ((rdb, RDB), (cache, b"old list")):
                with open(path, "wb") as f:
                    f.write(data)
            cmd = [sys.executable, os.path.join(HERE, "slot", "set_cf.py"), rdb, "1", write_tape(d, "19XXTE 1.6")]
            r = subprocess.run(cmd, capture_output=True, text=True, check=True)
            self.assertEqual(r.stdout, "cf=1\n")
            with open(rdb, "rb") as f:
                out = f.read()
            self.assertTrue(out.startswith(RDB))
            self.assertIn(b"Counter Factor=1", section(out, TE_SECTION))
            self.assertFalse(os.path.exists(cache))
            with open(cache, "wb") as f:
                f.write(b"new list")
            subprocess.run(cmd, check=True, capture_output=True)
            self.assertTrue(os.path.exists(cache))        # nothing added: the list is left alone


class SlotInfo(unittest.TestCase):
    def test_reports_the_tapes_rom_and_section(self):
        with tempfile.TemporaryDirectory() as d:
            slot = os.path.join(d, "slot")
            emu = os.path.join(slot, "emu", "Project64KVE")
            rom_dir = os.path.join(slot, "pfx32", "drive_c", "icons", "Project64k", "rom")
            os.makedirs(emu)
            os.makedirs(rom_dir)
            with open(os.path.join(emu, "Project64.rdb"), "wb") as f:
                f.write(RDB.replace(b"Save Type=SRAM", b"Save Type=SRAM\r\nx=1").replace(
                    b"RDRAM Size=4\r\nCounter Factor=2", b"RDRAM Size=4\r\nCounter Factor=3"))
            with open(os.path.join(rom_dir, "Super Smash Bros. (U) [!].z64"), "wb") as f:
                f.write(b"abc")
            out = io.StringIO()
            done = subprocess.CompletedProcess([], 0, b"", b"")
            with mock.patch.object(slot_info.subprocess, "run", return_value=done), redirect_stdout(out):
                slot_info.main(slot, write_tape(d, "Super Smash Bros. (U)"))
            info = json.loads(out.getvalue())
            self.assertEqual((info["rom"]["profile"], info["rom"]["file"], info["rom"]["good_name"]),
                             ("na", "Super Smash Bros. (U) [!].z64", "Super Smash Bros. (U) [!]"))
            self.assertEqual(info["rom"]["sha256"],
                             "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
            self.assertEqual(info["rom_database_counter_factor"], 3)


@unittest.skipUnless(shutil.which("rsync") and shutil.which("bash"), "needs bash and rsync")
class SetupSlot(unittest.TestCase):
    """slot/setup_slot.sh with stand-ins for Wine."""
    J_ROM = J_KREC + " [!].z64"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        bin_ = os.path.join(d, "bin")
        self.template = os.path.join(d, "template")
        self.rom_dir = os.path.join("pfx32", "drive_c", "icons", "Project64k", "rom")
        for p in (bin_, os.path.join(self.template, self.rom_dir),
                  os.path.join(self.template, "emu", "Project64KVE", "Plugin")):
            os.makedirs(p)
        for path in ("emu/Project64KVE/Project64KVE_laa.exe", "emu/Project64KVE/kailleraclient.dll",
                     "emu/Project64KVE/Plugin/Jabo.dll", "pfx32/system.reg", "pfx32/user.reg",
                     self.rom_dir + "/" + self.J_ROM):
            open(os.path.join(self.template, path), "w").close()
        for name, body in (("wineserver", "exit 0\n"),
                           ("wine", 'echo "    Graphics Dll    REG_SZ    Jabo.dll"\n'
                                    '[ -f "$WINEPREFIX/done" ] && echo PJ64KVEWrap.dll\n'
                                    "printf '%s\\n' 'C:\\icons\\Project64k\\rom'\n"
                                    '[ "$1" = regedit ] && : > "$WINEPREFIX/done"\nexit 0\n')):
            with open(os.path.join(bin_, name), "w") as f:
                f.write("#!/bin/sh\n" + body)
            os.chmod(os.path.join(bin_, name), 0o755)
        dll = os.path.join(d, "x.dll")
        open(dll, "w").close()
        self.env = dict(os.environ, PATH=bin_ + os.pathsep + os.environ["PATH"], TEMPLATE=self.template,
                        STUB_DLL=dll, WRAP_DLL=dll)
        self.slot = os.path.join(d, "slot1")

    def tearDown(self):
        self.tmp.cleanup()

    def setup_slot(self, *args):
        return subprocess.run(["bash", os.path.join(HERE, "slot", "setup_slot.sh"), self.slot] + list(args),
                              capture_output=True, text=True, env=self.env, timeout=60)

    def test_a_cache_that_does_not_list_the_rom_is_dropped(self):
        with open(os.path.join(self.template, self.rom_dir, "19XXTE 1.6.z64"), "w") as f:
            f.write("rom")
        self.assertEqual(self.setup_slot().returncode, 0)
        cache = os.path.join(self.slot, "emu", "Project64KVE", "Project64.cache")
        tape = write_tape(self.d, "19XXTE 1.6", "te.tape")
        listed = b"\x01\0C:\\icons\\Project64k\\rom\\19XXTE 1.6.z64\0\x02"
        for content, kept in ((b"\x01\0only J\0", False), (listed, True)):
            with open(cache, "wb") as f:
                f.write(content)
            r = self.setup_slot(tape)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(os.path.exists(os.path.join(self.slot, self.rom_dir, "19XXTE 1.6.z64")))
            self.assertEqual(os.path.exists(cache), kept, content)
        with open(cache, "wb") as f:                      # J slots are left as they are
            f.write(b"anything")
        self.assertEqual(self.setup_slot(write_tape(self.d, J_KREC, "j.tape")).returncode, 0)
        self.assertTrue(os.path.exists(cache))

    def test_a_missing_rom_is_copied_into_an_existing_slot(self):
        r = self.setup_slot()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cache = os.path.join(self.slot, "emu", "Project64KVE", "Project64.cache")
        open(cache, "w").close()
        r = self.setup_slot(write_tape(self.d, J_KREC, "j.tape"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.exists(cache))            # nothing new: the list is left alone
        tape = write_tape(self.d, "19XXTE 1.6", "te.tape")
        r = self.setup_slot(tape)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("19XXTE 1.6.z64", r.stderr)
        self.assertIn("template", r.stderr)
        with open(os.path.join(self.template, self.rom_dir, "19XXTE 1.6.z64"), "w") as f:
            f.write("rom")
        r = self.setup_slot(tape)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(self.slot, self.rom_dir, "19XXTE 1.6.z64")) as f:
            self.assertEqual(f.read(), "rom")
        self.assertFalse(os.path.exists(cache))           # the emulator has to list the ROMs again


class SessionListRom(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="slrom-")
        for i, game in enumerate((J_KREC, "Super Smash Bros. (U) [!]", "19XXTE 1.6", "SmashRemix2.0.1")):
            with open(os.path.join(self.d, "60aaaaa%d0102.krec" % i), "wb") as f:
                f.write(make_pj64k([inp(block(), block())], game=game, stamp=0x60AAAAA0 + i))

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def scan(self, *args):
        out = os.path.join(self.d, "part.json")
        with redirect_stdout(io.StringIO()):
            sessionlist.main(["scan", self.d, "--out", out] + list(args))
        with open(out) as f:
            part = json.load(f)
        return [e["rom"] for e in part["sessions"]], len(part["excluded"])

    def test_default_is_j_and_others_can_be_asked_for(self):
        self.assertEqual(self.scan(), (["j"], 3))
        self.assertEqual(self.scan("--rom", "na"), (["na"], 3))
        self.assertEqual(self.scan("--rom", "na,te16"), (["na", "te16"], 2))
        self.assertEqual(self.scan("--rom", "all"), (["j", "na", "te16"], 1))

    def test_lists_without_rom_still_merge(self):
        out = sessionlist.merge([{"sessions": [{"id": "a", "file": "a.krec", "size": 1, "sha256": "0", "stamp": 1,
                                                "date": "d", "layout": "KRC1", "players": 2, "frames": 60}]}])
        self.assertEqual(len(out["sessions"]), 1)


class Reports(unittest.TestCase):
    def test_manifest_sidecar_and_csv_say_which_rom(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "60aaaaaa0102.krec")
            with open(path, "wb") as f:
                f.write(krec("19XXTE 1.6"))
            out = os.path.join(d, "out")
            man = run_krec.run_krec("60aaaaaa0102", 1, out, None, launcher=test_runner.StubLauncher(["empty"]),
                                    source={"path": path, "file": os.path.basename(path)})
            self.assertEqual((man["status"], man["rom"]), ("completed", "te16"), man)

            def load(name):
                with open(os.path.join(out, "60aaaaaa0102", name), encoding="utf-8") as f:
                    return json.load(f)
            self.assertEqual(load("manifest.json")["rom"], "te16")
            self.assertEqual(load("krec.json")["session"]["rom"], "te16")
            rom = load("sidecar.json")["rom"]
            self.assertEqual((rom["profile"], rom["good_name"]), ("te16", "19XX TE 1.6"))
            run_batch.write_manifest_csv(out)
            with open(os.path.join(out, "manifest.csv"), encoding="utf-8") as f:
                self.assertEqual([r["rom"] for r in csv.DictReader(f)], ["te16"])


START = 0x10000000


def quiet_tape(presses, n=3000, moving=1500):
    """2 players' controller words: stick motion for `moving` frames, then quiet. presses: (frame, port, length)."""
    rows = [[((f * 7) % 100) << 8 if f < moving else 0, 0] for f in range(n)]
    for frame, port, length in presses:
        for f in range(frame, frame + length):
            rows[f][port] |= START
    return rows


class HoldToPause(unittest.TestCase):
    QUIT = [(600, 0, 40), (700, 1, 1)]

    def rows(self, presses):
        rows = quiet_tape(presses)
        rows[700][0] |= 0xE0100000                        # A+B+Z+R while paused
        return rows

    def test_vanilla_pauses_on_the_press_and_19xxte_on_the_31st_frame(self):
        rows = self.rows([(600, 0, 40)])
        self.assertEqual(check.estimate_match_length(rows, 2, 0), (600, "abort"))
        self.assertEqual(check.estimate_match_length(rows, 2, 0, start_hold=31), (630, "abort"))

    def test_a_short_press_does_not_pause_19xxte(self):
        rows = self.rows([(600, 0, 30)])
        self.assertEqual(check.estimate_match_length(rows, 2, 0), (600, "abort"))
        self.assertEqual(check.estimate_match_length(rows, 2, 0, start_hold=31)[1], "quiet")

    def test_start_burst_counts_only_presses_long_enough_to_pause(self):
        taps = quiet_tape([(1100, 0, 1), (1140, 0, 1)])
        self.assertEqual(check.start_burst_after_end(taps, 2, 0, 1000, 1500), 1100)
        self.assertIsNone(check.start_burst_after_end(taps, 2, 0, 1000, 1500, start_hold=31))
        holds = quiet_tape([(1100, 0, 35), (1150, 0, 35)])
        self.assertEqual(check.start_burst_after_end(holds, 2, 0, 1000, 1500, start_hold=31), 1100)


if __name__ == "__main__":
    unittest.main()
