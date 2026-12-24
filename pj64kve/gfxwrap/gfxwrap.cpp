// PJ64KVEWrap.dll: a Gfx 1.3 video plugin that forwards everything to the real
// Jabo plugin and, once per UpdateScreen after the stand-in Kaillera client has started the
// game, copies PJ64's RDRAM into a shared ring file (ring.h) that ../capture.py consumes.
//
// Environment:
//   PJ64KVE_RING     Windows path of the ring file (created by capture.py). Without it the
//                    plugin is a pure pass-through.
//   PJ64KVE_OUT      directory for recorder.log (plugin log)
//   PJ64KVE_NORENDER=1  do not draw: ProcessDList is not forwarded, only its effect on the game is
//                    reproduced (see SkipDisplayList). The plugin itself draws unless told not to; the
//                    runner asks for no drawing by default. What it really does is written to
//                    PJ64KVE_OUT/RENDER_MODE, which the runner checks.
//   PJ64KVE_FORWARD  plugin to forward to (default: first line of PJ64KVEWrap.fwd next to this
//                    DLL, else Jabo_Direct3D7.dll)
#include <windows.h>

#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <string>
#include <thread>

#include "atomicfile.h"
#include "ring.h"

#define EXPORT extern "C" __declspec(dllexport)
#define CALL __cdecl

// ---- Gfx 1.3 (Spec/Gfx #1.3.h) ----
struct PLUGIN_INFO
{
    WORD Version;
    WORD Type;
    char Name[100];
    BOOL NormalMemory;
    BOOL MemoryBswaped;
};

struct GFX_INFO
{
    HWND hWnd;
    HWND hStatusBar;
    BOOL MemoryBswaped;
    BYTE* HEADER;
    BYTE* RDRAM;
    BYTE* DMEM;
    BYTE* IMEM;
    DWORD* MI_INTR_REG;
    DWORD* DPC_START_REG;
    DWORD* DPC_END_REG;
    DWORD* DPC_CURRENT_REG;
    DWORD* DPC_STATUS_REG;
    DWORD* DPC_CLOCK_REG;
    DWORD* DPC_BUFBUSY_REG;
    DWORD* DPC_PIPEBUSY_REG;
    DWORD* DPC_TMEM_REG;
    DWORD* VI_STATUS_REG;
    DWORD* VI_ORIGIN_REG;
    DWORD* VI_WIDTH_REG;
    DWORD* VI_INTR_REG;
    DWORD* VI_V_CURRENT_LINE_REG;
    DWORD* VI_TIMING_REG;
    DWORD* VI_V_SYNC_REG;
    DWORD* VI_H_SYNC_REG;
    DWORD* VI_LEAP_REG;
    DWORD* VI_H_START_REG;
    DWORD* VI_V_START_REG;
    DWORD* VI_V_BURST_REG;
    DWORD* VI_X_SCALE_REG;
    DWORD* VI_Y_SCALE_REG;
    void (*CheckInterrupts)(void);
};

namespace
{
// ---------------------------------------------------------------- forwarding
HMODULE g_Jabo = nullptr;
std::once_flag g_LoadOnce;
std::string g_ForwardName;

std::filesystem::path OwnDir()
{
    HMODULE self = nullptr;
    GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                       reinterpret_cast<LPCSTR>(&OwnDir), &self);
    char buf[MAX_PATH * 2];
    DWORD n = GetModuleFileNameA(self, buf, sizeof(buf));
    return std::filesystem::path(std::string(buf, n)).parent_path();
}

void LoadJabo()
{
    std::call_once(g_LoadOnce, []() {
        std::string name;
        if (const char* e = std::getenv("PJ64KVE_FORWARD"); e && *e)
        {
            name = e;
        }
        else
        {
            std::ifstream f(OwnDir() / "PJ64KVEWrap.fwd");
            std::getline(f, name);
            while (!name.empty() && (name.back() == '\r' || name.back() == ' ')) name.pop_back();
        }
        if (name.empty()) name = "Jabo_Direct3D7.dll";
        g_ForwardName = name;
        g_Jabo = LoadLibraryA((OwnDir() / name).string().c_str());
    });
}

template <typename F>
F Fwd(const char* name)
{
    LoadJabo();
    return g_Jabo ? reinterpret_cast<F>(GetProcAddress(g_Jabo, name)) : nullptr;
}

// ---------------------------------------------------------------- not drawing (PJ64KVE_NORENDER=1)
bool g_NoRender = false;
DWORD* g_MiIntr = nullptr;
void (*g_CheckInterrupts)(void) = nullptr;

// What Jabo_Direct3D7 does to the emulated machine for one display list, measured over a whole
// session (14948 lists): it ORs the DP interrupt bit into MI_INTR_REG and calls CheckInterrupts
// before ProcessDList returns. No DPC or VI register and no RDRAM/DMEM/IMEM byte changes.
void SkipDisplayList()
{
    *g_MiIntr |= 0x20;                  // MI_INTR_DP
    g_CheckInterrupts();
}

// Display lists handled each way, for RENDER_MODE.
std::atomic<uint32_t> g_Skipped{0}, g_Forwarded{0};

// Test only (PJ64KVE_PROBE=1, drawing): does Jabo raise the DP interrupt for every list, as
// SkipDisplayList assumes? Counts go to recorder.log when the ring closes.
bool g_Probe = false;
bool g_SawDpCall = false;               // CheckInterrupts was called with the DP bit set
uint32_t g_NoDpCall = 0, g_DpClearAfter = 0, g_DpSetBefore = 0;

void ProbeCheckInterrupts()
{
    if (*g_MiIntr & 0x20) g_SawDpCall = true;
    g_CheckInterrupts();
}

bool Skipping() { return g_NoRender && g_MiIntr && g_CheckInterrupts; }

// ---------------------------------------------------------------- stub access
typedef int(__cdecl* IntFn)(void);
int StubCall(const char* name, IntFn& cache)
{
    if (!cache)
    {
        HMODULE m = GetModuleHandleA("kailleraclient.dll");
        if (m) cache = reinterpret_cast<IntFn>(GetProcAddress(m, name));
    }
    return cache ? cache() : 0;
}
int StubFrameIndex() { static IntFn f; return StubCall("stubFrameIndex", f); }
int StubFinished() { static IntFn f; return StubCall("stubFinished", f); }

// ---------------------------------------------------------------- the ring
std::string g_OutDir;
HWND g_Window = nullptr;
const uint8_t* g_Rdram = nullptr;
size_t g_RdramBytes = 0;                // committed bytes at g_Rdram (up to 8 MB; PJ64 may commit only 4 MB)
volatile uint8_t* g_Ring = nullptr;     // mapped ring file
uint32_t g_NSlots = 0;
std::atomic<bool> g_BadLayout{false};
std::atomic<bool> g_Started{false};                 // the game has started: frames are being published
std::atomic<bool> g_Closed{false};                  // ring closed by us
uint32_t g_Updates = 0;
std::mutex g_Mutex;                     // UpdateScreen vs the watcher thread vs RomClosed
std::atomic<bool> g_WatcherStarted{false};

inline volatile uint32_t* U32(uint32_t off) { return reinterpret_cast<volatile uint32_t*>(g_Ring + off); }

void Log(const std::string& line)
{
    if (g_OutDir.empty()) return;
    std::ofstream f(std::filesystem::path(g_OutDir) / "recorder.log", std::ios::app);
    f << line << "\n";
}

// What the plugin does with display lists and how many it has handled so far. Written at the start
// (the runner stops at once when it is missing or wrong) and again when the ring closes.
void WriteRenderMode()
{
    if (g_OutDir.empty()) return;
    const std::string text = std::string("mode=") + (Skipping() ? "norender" : "draw") +
                             " skipped=" + std::to_string(g_Skipped.load()) +
                             " forwarded=" + std::to_string(g_Forwarded.load()) + "\n";
    if (!WriteFileAtomically(std::filesystem::path(g_OutDir) / "RENDER_MODE", text))
        Log("[ERROR] cannot write RENDER_MODE");
}

bool OpenRing(const char* path)
{
    HANDLE f = CreateFileA(path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_EXISTING, 0, nullptr);
    if (f == INVALID_HANDLE_VALUE) { Log("[ERROR] cannot open ring " + std::string(path)); return false; }
    LARGE_INTEGER sz;
    GetFileSizeEx(f, &sz);
    HANDLE m = CreateFileMappingA(f, nullptr, PAGE_READWRITE, 0, 0, nullptr);
    void* p = m ? MapViewOfFile(m, FILE_MAP_ALL_ACCESS, 0, 0, 0) : nullptr;
    if (!p) { Log("[ERROR] cannot map ring"); return false; }
    g_Ring = static_cast<volatile uint8_t*>(p);
    if (*U32(RING_OFF_MAGIC) != RING_MAGIC || *U32(RING_OFF_STRIDE) != RING_STRIDE ||
        sz.QuadPart < static_cast<LONGLONG>(RING_HDR) + static_cast<LONGLONG>(*U32(RING_OFF_NSLOTS)) * RING_STRIDE)
    {
        Log("[ERROR] ring header mismatch");
        g_Ring = nullptr;
        return false;
    }
    g_NSlots = *U32(RING_OFF_NSLOTS);
    return true;
}

// Close the ring once (the consumer finalizes the last match when it sees `closed`). Caller holds
// g_Mutex, so a frame is either fully published before the close or not published at all.
void CloseRingLocked(bool aborted)
{
    if (!g_Ring || g_Closed) return;
    g_Closed = true;
    WriteRenderMode();                  // before the consumer can see `closed` and finish
    if (g_Probe && !Skipping())
        Log("dp probe: lists=" + std::to_string(g_Forwarded.load()) + " without_interrupt_call=" +
            std::to_string(g_NoDpCall) + " dp_clear_on_return=" + std::to_string(g_DpClearAfter) +
            " dp_already_set_before=" + std::to_string(g_DpSetBefore));
    *U32(RING_OFF_ABORTED) = aborted ? 1 : 0;
    MemoryBarrier();
    *U32(RING_OFF_CLOSED) = 1;
    char b[160];
    std::snprintf(b, sizeof(b), "ring closed (%s): published=%u waits=%u wait_ms_total=%u wait_ms_max=%u",
                  aborted ? "aborted" : "tape finished", *U32(RING_OFF_PROD), *U32(RING_OFF_WAITS),
                  *U32(RING_OFF_WAITMS), *U32(RING_OFF_WAITMAX));
    Log(b);
}

void CloseRing(bool aborted)
{
    std::lock_guard<std::mutex> lock(g_Mutex);
    CloseRingLocked(aborted);
}

// Bytes of the 8 MB at g_Rdram that are committed (PJ64 commits 4 MB).
size_t CommittedRdramBytes()
{
    size_t n = 0;
    while (n < RING_RDRAM)
    {
        MEMORY_BASIC_INFORMATION mbi;
        if (!VirtualQuery(g_Rdram + n, &mbi, sizeof(mbi)) || mbi.State != MEM_COMMIT ||
            (mbi.Protect & (PAGE_NOACCESS | PAGE_GUARD)))
            break;
        size_t step = mbi.RegionSize - static_cast<size_t>(g_Rdram + n - static_cast<const uint8_t*>(mbi.BaseAddress));
        if (step == 0) break;
        n += step;
    }
    return n > RING_RDRAM ? RING_RDRAM : n;
}

void WatcherThread()
{
    // UpdateScreen stops being called once the stub ends the game: still close the ring, and when
    // the consumer is done, close the emulator window.
    for (;;)
    {
        Sleep(200);
        if (!g_Closed && StubFinished())
        {
            for (int k = 0; k < 10 && !g_Closed; k++) Sleep(200);   // let UpdateScreen publish the tail first
            CloseRing(false);
        }
        if (g_Closed && *U32(RING_OFF_DONE))
        {
            if (g_Window)
            {
                HWND root = GetAncestor(g_Window, GA_ROOT);
                PostMessageA(root ? root : g_Window, WM_CLOSE, 0, 0);
            }
            return;
        }
    }
}

void OnUpdateScreen()
{
    if (!g_Ring || g_BadLayout || g_Closed) return;
    g_Updates++;
    const int frame = StubFrameIndex();
    if (frame <= 0) return;                            // the game has not started
    std::lock_guard<std::mutex> lock(g_Mutex);         // the watcher cannot close the ring mid-publish
    if (g_Closed) return;
    if (!g_Started)
    {
        g_RdramBytes = CommittedRdramBytes();
        char b[96];
        std::snprintf(b, sizeof(b), "RDRAM committed bytes at game start: %zu", g_RdramBytes);
        Log(b);
        if (g_RdramBytes < 0x400000)                   // a partial capture must not look like a recording
        {
            Log("[ERROR] RDRAM not fully readable; not recording");
            *U32(RING_OFF_BADLAYOUT) = 1;
            g_BadLayout = true;
            CloseRingLocked(true);
            return;
        }
        g_Started = true;
        if (!g_WatcherStarted.exchange(true)) std::thread(WatcherThread).detach();
    }
    const int finished = StubFinished();

    uint32_t prod = *U32(RING_OFF_PROD);
    if (prod - *U32(RING_OFF_CONS) >= g_NSlots)       // ring full: wait for the consumer, at most 60 s
    {
        const DWORD t0 = GetTickCount();
        while (prod - *U32(RING_OFF_CONS) >= g_NSlots && GetTickCount() - t0 < 60000) Sleep(1);
        const uint32_t ms = GetTickCount() - t0;
        *U32(RING_OFF_WAITS) = *U32(RING_OFF_WAITS) + 1;
        *U32(RING_OFF_WAITMS) = *U32(RING_OFF_WAITMS) + ms;
        if (ms > *U32(RING_OFF_WAITMAX)) *U32(RING_OFF_WAITMAX) = ms;
        if (prod - *U32(RING_OFF_CONS) >= g_NSlots)
        {
            Log("[ERROR] consumer stalled for 60 s; ring aborted, no more frames are published");
            CloseRingLocked(true);
            return;
        }
    }
    volatile uint8_t* slot = g_Ring + RING_HDR + static_cast<size_t>(prod % g_NSlots) * RING_STRIDE;
    std::memcpy(const_cast<uint8_t*>(slot) + 4096, g_Rdram, g_RdramBytes);
    *reinterpret_cast<volatile uint32_t*>(slot + 0) = prod;
    *reinterpret_cast<volatile uint32_t*>(slot + 4) = static_cast<uint32_t>(frame);
    *reinterpret_cast<volatile uint32_t*>(slot + 8) = static_cast<uint32_t>(finished);
    *reinterpret_cast<volatile uint32_t*>(slot + 12) = g_Updates;
    MemoryBarrier();
    *U32(RING_OFF_PROD) = prod + 1;
    if (finished) CloseRingLocked(false);
}

void InitFromEnvironment()
{
    static bool done = false;
    if (done) return;
    done = true;
    if (const char* o = std::getenv("PJ64KVE_OUT"); o && *o)
    {
        g_OutDir = o;
        std::error_code ec;
        std::filesystem::create_directories(g_OutDir, ec);
    }
    if (const char* r = std::getenv("PJ64KVE_RING"); r && *r) OpenRing(r);
    if (const char* n = std::getenv("PJ64KVE_NORENDER"); n && !std::strcmp(n, "1")) g_NoRender = true;
    if (const char* p = std::getenv("PJ64KVE_PROBE"); p && !std::strcmp(p, "1")) g_Probe = true;
}
} // namespace

// ---------------------------------------------------------------- the exports
EXPORT void CALL CaptureScreen(char* dir)
{
    if (auto f = Fwd<void(CALL*)(char*)>("CaptureScreen")) f(dir);
}
EXPORT void CALL ChangeWindow(void)
{
    if (auto f = Fwd<void(CALL*)()>("ChangeWindow")) f();
}
EXPORT void CALL CloseDLL(void)
{
    if (g_Started) CloseRing(!StubFinished());
    if (auto f = Fwd<void(CALL*)()>("CloseDLL")) f();
}
EXPORT void CALL DllAbout(HWND h)
{
    if (auto f = Fwd<void(CALL*)(HWND)>("DllAbout")) f(h);
}
EXPORT void CALL DllConfig(HWND h)
{
    if (auto f = Fwd<void(CALL*)(HWND)>("DllConfig")) f(h);
}
EXPORT void CALL DllTest(HWND h)
{
    if (auto f = Fwd<void(CALL*)(HWND)>("DllTest")) f(h);
}
EXPORT void CALL DrawScreen(void)
{
    if (auto f = Fwd<void(CALL*)()>("DrawScreen")) f();
}
EXPORT void CALL GetDllInfo(PLUGIN_INFO* info)
{
    if (auto f = Fwd<void(CALL*)(PLUGIN_INFO*)>("GetDllInfo")) f(info);
}
EXPORT BOOL CALL InitiateGFX(GFX_INFO info)
{
    InitFromEnvironment();
    g_Window = info.hWnd;
    g_MiIntr = info.MI_INTR_REG;
    g_CheckInterrupts = info.CheckInterrupts;
    WriteRenderMode();                  // before "RDRAM attached" below, which the runner waits for
    Log(Skipping() ? "PJ64KVEWrap: not drawing (PJ64KVE_NORENDER=1)" : "PJ64KVEWrap: drawing");
    if (g_Ring)
    {
        if (!info.MemoryBswaped || !info.RDRAM)
        {
            Log("[ERROR] RDRAM is not in the word-swapped layout; not recording");
            *U32(RING_OFF_BADLAYOUT) = 1;
            g_BadLayout = true;
            CloseRing(true);
        }
        else
        {
            g_Rdram = info.RDRAM;
            Log("PJ64KVEWrap: RDRAM attached, forwarding to " + g_ForwardName);
        }
    }
    LoadJabo();
    if (!g_Jabo) Log("[ERROR] cannot load the forward target " + g_ForwardName);
    auto f = Fwd<BOOL(CALL*)(GFX_INFO)>("InitiateGFX");
    if (g_Probe && g_CheckInterrupts) info.CheckInterrupts = ProbeCheckInterrupts;
    return f ? f(info) : FALSE;
}
EXPORT void CALL MoveScreen(int x, int y)
{
    if (auto f = Fwd<void(CALL*)(int, int)>("MoveScreen")) f(x, y);
}
EXPORT void CALL ProcessDList(void)
{
    if (Skipping()) { g_Skipped++; SkipDisplayList(); return; }
    g_Forwarded++;
    auto f = Fwd<void(CALL*)()>("ProcessDList");
    if (!f) return;
    if (!g_Probe || !g_MiIntr) { f(); return; }
    if (*g_MiIntr & 0x20) g_DpSetBefore++;
    g_SawDpCall = false;
    f();
    if (!g_SawDpCall) g_NoDpCall++;
    if (!(*g_MiIntr & 0x20)) g_DpClearAfter++;
}
EXPORT void CALL ProcessRDPList(void)
{
    if (auto f = Fwd<void(CALL*)()>("ProcessRDPList")) f();
}
EXPORT void CALL RomClosed(void)
{
    if (g_Started) CloseRing(!StubFinished());
    if (auto f = Fwd<void(CALL*)()>("RomClosed")) f();
}
EXPORT void CALL RomOpen(void)
{
    if (auto f = Fwd<void(CALL*)()>("RomOpen")) f();
}
EXPORT void CALL ShowCFB(void)
{
    if (auto f = Fwd<void(CALL*)()>("ShowCFB")) f();
}
EXPORT void CALL UpdateScreen(void)
{
    if (auto f = Fwd<void(CALL*)()>("UpdateScreen")) f();
    OnUpdateScreen();
}
EXPORT void CALL ViStatusChanged(void)
{
    if (auto f = Fwd<void(CALL*)()>("ViStatusChanged")) f();
}
EXPORT void CALL ViWidthChanged(void)
{
    if (auto f = Fwd<void(CALL*)()>("ViWidthChanged")) f();
}
