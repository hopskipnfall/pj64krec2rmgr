// Feeds a recorded frame script to the C++ smash64 recorder (Source/RMG-Core/Replay/ in
// hopskipnfall/RMG-K at ffb63b62) and prints each finished match's uncompressed event stream as hex.
// Built and run by ../test_cpp_parity.py; not part of RMG-K.
//   harness SCRIPT   lines: "w8 ADDR VAL", "w32 ADDR VAL" (hex), "step NOW_MS", "stop"
//   output:          "MATCH <recordedAtEpochMillis>" then one hex line per match
#include "Replay/Smash64Recorder.hpp"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <memory>
#include <sstream>
#include <string>
#include <vector>

using namespace rmgk::replay;
using namespace rmgk::replay::smash64;

int main(int argc, char** argv)
{
    if (argc < 2) { std::fprintf(stderr, "usage: harness SCRIPT\n"); return 2; }
    std::ifstream in(argv[1]);
    std::vector<std::uint32_t> words(0x800000u / 4u, 0u);
    RdramView view(words.data(), words.size() * 4u);

    static const std::string kNames[4] = {"P1 \xE9\xB4\xBA", "", "Third", ""};
    static const AppliedCheatView kCheats[2] = {{0u, 0x810A28F8u, 0x0FF0u}, {1u, 0x800A28F7u, 0x00FFu}};
    SessionSettingsData ss;
    ss.countPerOp = 2; ss.countPerOpDenomPot = 0; ss.siDmaDuration = 2304;
    ss.expansionPak = 1; ss.saveType = 2; ss.randomizeInterrupt = 0; ss.saveSource = 1;
    ss.gfxPlugin = MakePluginId("C:\\emu\\Plugin\\Jabo_Direct3D7.dll");
    ss.rspPlugin = MakePluginId("RSP.dll");
    ss.frameBufferEmulation = kFbEmulationUnknown;

    auto rec = std::make_unique<Smash64Recorder>();
    std::vector<FinishedMatch> done;
    rec->StartSession(
        {true, "Nintendo All-Star! Dairantou Smash Brothers (J) [!]", "harness"},
        [&]() {
            MatchOpenMetadataView m{};
            for (int i = 0; i < 4; ++i) { m.playerNames[i] = kNames[i]; }
            m.sessionSettings = ss;
            m.cheats = std::span<const AppliedCheatView>(kCheats, 2);
            m.saveDataAvailable = false;
            return m;
        },
        [&](FinishedMatch fm) { done.push_back(std::move(fm)); });

    std::string line;
    while (std::getline(in, line))
    {
        std::istringstream ls(line);
        std::string op;
        ls >> op;
        if (op == "w8" || op == "w32")
        {
            unsigned long a = 0, v = 0;
            ls >> std::hex >> a >> v;
            std::uint32_t& w = words[(a & 0x7FFFFFu) / 4u];
            if (op == "w32") { w = static_cast<std::uint32_t>(v); }
            else
            {
                const unsigned sh = (3u - (a & 3u)) * 8u;
                w = (w & ~(0xFFu << sh)) | (static_cast<std::uint32_t>(v & 0xFFu) << sh);
            }
        }
        else if (op == "step")
        {
            unsigned long long now = 0;
            ls >> std::dec >> now;
            rec->StepFrame(view, now);
        }
        else if (op == "stop") { rec->StopSession(view); }
    }
    // a run that ended without "stop" is left as is
    for (const FinishedMatch& m : done)
    {
        std::printf("MATCH %llu\n", static_cast<unsigned long long>(m.header.recordedAtEpochMillis));
        m.events.buffer.ForEachSlice([&](const std::uint8_t* p, std::size_t n) {
            for (std::size_t i = 0; i < n; ++i) { std::printf("%02x", p[i]); }
        });
        std::printf("\n");
    }
    return 0;
}
