# Tape format (`PJTAPE01`)

A tape is one Project64k krec reduced to what the PJ64KVE playback stub and
the recorder need. `tape.py` writes and reads it; the C stub parses exactly
this. All integers are little-endian.

```
offset 0   8 bytes   magic "PJTAPE01"
offset 8   u32       header length H
offset 12  H bytes   header: UTF-8 JSON
offset 12+H          events until end of file
```

## Header (JSON object)

| key | value |
|---|---|
| `game_name` | hex string of the name the emulator is given to start the game (`emulator_name` in `roms.py`); it says which ROM the tape is for |
| `player` | the recorder's own player number, from 1 |
| `num_players` | player count |
| `epoch` | krec timestamp, Unix seconds (the stamp `convert.output_name` uses) |
| `cf` | counter factor, 1-6 |
| `cf_source` | text: how cf was chosen (`argument`, `nick/chat hint cfN (...)`, `default (...)`) |
| `names` | 4 hex strings, raw cp932 nicks (empty string = unknown). Taken from the first drop record of each slot, or the caller's names |
| `cheats` | list of `[address, value, size]` integers. `address` and `value` are the GameShark code as `convert.py` decodes it (address keeps its 0x80/0x81 type byte); `size` is the write width in bytes (1 for 0x80, 2 for 0x81, 0 when the type byte is neither: 28 of the 703 vanilla J krecs carry such garbled codes, which the recorder should skip). Unique codes of all applied cheat transmissions, in order |

Bytes are never put in JSON as text: hex only, so no encoding is involved.

## Events

Each event: `u8 type, u32 length, payload[length]`, in recorded order.

| type | meaning | payload |
|---|---|---|
| 1 | values | the krec's 0x01 record payload, verbatim (24 bytes per player; zero length is kept and is a delay frame) |
| 3 | chat | `nick \0 msg`, raw cp932, msg without its terminator |
| 4 | drop | `nick \0 <u8 player>` (the krec's u16 slot, 0-255) |

Every 0x01 record becomes exactly one type-1 event, including empty ones.
The krec's end record (0x05) is not written; end of file ends the tape.
