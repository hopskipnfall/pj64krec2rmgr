/* Stand-in kailleraclient.dll: plays a tape into Project64KVE.
 * Thin Windows layer over tape_play.c. */
#include <windows.h>
#include <stdio.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include "tape_play.h"
#include "autostart.h"

/* Callbacks are called through call_any(), so the callee may be either
 * stdcall or cdecl; the declared type here is irrelevant. */
struct kailleraInfos {
    char *appName;
    char *gameList;
    void *gameCallback;
    void *chatReceivedCallback;
    void *clientDroppedCallback;
    void *moreInfosCallback;
};

/* Calls fn(a, b, c) with 3 pushed args; ESP is saved in ESI (callee-saved in
 * both conventions) and restored afterwards, so a stdcall callee (pops its
 * args) and a cdecl callee (leaves them) both leave the stack balanced. */
static int call_any(void *fn, unsigned a, unsigned b, unsigned c)
{
    int r;
    __asm__ volatile(
        "movl %%esp, %%esi\n\t"
        "pushl %%edx\n\t"
        "pushl %%ecx\n\t"
        "pushl %%ebx\n\t"
        "call *%%edi\n\t"
        "movl %%esi, %%esp\n\t"
        : "=a"(r), "+c"(b), "+d"(c)
        : "b"(a), "D"(fn)
        : "esi", "memory", "cc");
    (void)b; (void)c;
    return r;
}

static struct kailleraInfos infos;
static void on_chat(void *ud, const char *nick, const char *msg);
static void on_drop(void *ud, const char *nick, int player);
static tape_play st;
static char tape_path[MAX_PATH];

static void write_marker(const char *name, const char *text)
{
    char p[MAX_PATH + 32];
    char *slash, *s2;
    FILE *f;
    strncpy(p, tape_path, MAX_PATH - 1);
    p[MAX_PATH - 1] = 0;
    slash = strrchr(p, '\\');
    s2 = strrchr(p, '/');
    if (s2 > slash) slash = s2;
    if (slash) slash[1] = 0; else p[0] = 0; /* no tape path: cwd */
    strcat(p, name);
    f = fopen(p, "wb");
    if (f) {
        if (text) fprintf(f, "%s\n", text);
        fclose(f);
    }
}

static void fail(const char *reason)
{
    write_marker("PJ64KVE_ERROR", reason);
}

static INIT_ONCE once = INIT_ONCE_STATIC_INIT;

static BOOL CALLBACK do_open(PINIT_ONCE o, PVOID p, PVOID *c)
{
    DWORD n;
    (void)o; (void)p; (void)c;
    n = GetEnvironmentVariableA("PJ64KVE_TAPE", tape_path, MAX_PATH);
    if (n == 0 || n >= MAX_PATH) {
        tape_path[0] = 0;
        fail("PJ64KVE_TAPE is not set or too long");
        return TRUE;
    }
    if (tape_play_open(&st, tape_path)) {
        fail("cannot open or parse tape");
        return TRUE;
    }
    st.on_chat = on_chat;
    st.on_drop = on_drop;
    return TRUE;
}

static void ensure_open(void)
{
    InitOnceExecuteOnce(&once, do_open, NULL, NULL);
}

static void on_chat(void *ud, const char *nick, const char *msg)
{
    (void)ud;
    if (infos.chatReceivedCallback)
        call_any(infos.chatReceivedCallback, (unsigned)(UINT_PTR)nick, (unsigned)(UINT_PTR)msg, 0);
}

static void on_drop(void *ud, const char *nick, int player)
{
    (void)ud;
    if (infos.clientDroppedCallback)
        call_any(infos.clientDroppedCallback, (unsigned)(UINT_PTR)nick, (unsigned)player, 0);
}

static DWORD WINAPI game_thread(LPVOID arg)
{
    (void)arg;
    if (infos.gameCallback)
        call_any(infos.gameCallback, (unsigned)(UINT_PTR)st.game_name, (unsigned)st.player, (unsigned)st.num_players);
    return 0;
}

int WINAPI kailleraGetVersion(char *version)
{
    if (version) strcpy(version, "0.9");
    return 0;
}

static int frames_now(void) { return *(volatile int *)&st.frames; }

static void tape_dir(char *out, size_t cap)
{
    char *a, *b;
    strncpy(out, tape_path, cap - 1);
    out[cap - 1] = 0;
    a = strrchr(out, '\\');
    b = strrchr(out, '/');
    if (b > a) a = b;
    if (a) a[1] = 0; else out[0] = 0;
}

int WINAPI kailleraInit(void)
{
    char d[MAX_PATH];
    ensure_open();
    tape_dir(d, sizeof d);
    autostart_begin(d, frames_now);
    return 0;
}

int WINAPI kailleraShutdown(void)
{
    return 0;
}

int WINAPI kailleraSetInfos(struct kailleraInfos *i)
{
    if (i) infos = *i;
    return 0;
}

int WINAPI kailleraSelectServerDialog(HWND parent)
{
    HANDLE h;
    (void)parent;
    ensure_open();
    autostart_note_dialog();
    if (!st.data) return 0;
    h = CreateThread(NULL, 0, game_thread, NULL, 0, NULL);
    if (h) CloseHandle(h);
    return 0;
}

/* PJ64k does not always ask for input again after the last values record (seen when the
 * tape ends right after a player drop). After the last record is served, give it a grace
 * period; if it does not call again, declare the tape finished ourselves. */
#define END_GRACE_MS 15000
static volatile LONG grace_started;

static DWORD WINAPI end_grace_thread(LPVOID arg)
{
    DWORD t0 = GetTickCount();
    (void)arg;
    while (GetTickCount() - t0 < END_GRACE_MS) {
        if (st.finished) return 0;
        Sleep(100);
    }
    if (!st.finished) {
        st.finished = 1;
        write_marker("PJ64KVE_DONE", NULL);
    }
    return 0;
}

int WINAPI kailleraModifyPlayValues(void *values, int size)
{
    int r;
    (void)size; /* the local input size; the recorded record is the full set */
    ensure_open();
    if (!st.data) return -1;
    if (st.finished) return -1;
    autostart_gate(st.frames);
    r = tape_play_next(&st, values, 4096);
    if (r == TAPE_PLAY_END) {
        write_marker("PJ64KVE_DONE", NULL);
        return -1;
    }
    if (r < 0) {
        st.finished = 1;
        fail("corrupt tape or oversized values record");
        return -1;
    }
    if (r >= 0 && tape_play_at_last_values(&st) && !InterlockedExchange(&grace_started, 1)) {
        HANDLE h = CreateThread(NULL, 0, end_grace_thread, NULL, 0, NULL);
        if (h) CloseHandle(h);
    }
    return r;
}

int WINAPI kailleraChatSend(char *text)
{
    (void)text;
    return 0;
}

int WINAPI kailleraEndGame(void)
{
    return 0;
}

/* Extras for the wrapper (cdecl). */
__declspec(dllexport) int __cdecl stubFrameIndex(void) { return *(volatile int *)&st.frames; }
__declspec(dllexport) int __cdecl stubFinished(void) { return *(volatile int *)&st.finished; }
__declspec(dllexport) const char *__cdecl stubTapePath(void) { ensure_open(); return tape_path; }
__declspec(dllexport) int __cdecl stubGetHeader(char *json, int cap)
{
    int n;
    ensure_open();
    if (!st.header || cap <= 0) return -1;
    n = (int)st.header_len;
    if (n >= cap) n = cap - 1;
    if (json) { memcpy(json, st.header, n); json[n] = 0; }
    return n;
}
