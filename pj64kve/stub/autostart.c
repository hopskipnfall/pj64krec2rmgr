/* See autostart.h. Runs on its own thread, started from kailleraInit(). */
#include <windows.h>
#include <commctrl.h>
#include <stdio.h>
#include <string.h>
#include <wchar.h>
#include <stdlib.h>
#include <stdarg.h>
#include "autostart.h"

static volatile LONG dialog_seen;
static int (*frames_fn)(void);
static char logpath[MAX_PATH + 32];
static FILE *logf;

static void L(const char *fmt, ...)
{
    va_list ap;
    SYSTEMTIME t;
    if (!logf) return;
    GetLocalTime(&t);
    fprintf(logf, "%02d:%02d:%02d.%03d ", t.wHour, t.wMinute, t.wSecond, t.wMilliseconds);
    va_start(ap, fmt);
    vfprintf(logf, fmt, ap);
    va_end(ap);
    fputc('\n', logf);
    fflush(logf);
}

static int shot_every = -1;
static char gate_dir[MAX_PATH];

void autostart_gate(int frame)
{
    char p[MAX_PATH + 40], q[MAX_PATH + 48];
    HANDLE h;
    int i;
    if (shot_every < 0) {
        char e[16];
        shot_every = GetEnvironmentVariableA("PJ64KVE_SHOT_EVERY", e, sizeof e) ? atoi(e) : 0;
    }
    if (shot_every <= 0 || frame % shot_every) return;
    snprintf(p, sizeof p, "%sgate_%d", gate_dir, frame);
    snprintf(q, sizeof q, "%s.done", p);
    h = CreateFileA(p, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, 0, NULL);
    if (h != INVALID_HANDLE_VALUE) CloseHandle(h);
    for (i = 0; i < 300 && GetFileAttributesA(q) == INVALID_FILE_ATTRIBUTES; i++) Sleep(100);
}

/* A failed start is reported to the runner as PJ64KVE_ERROR next to the tape. */
static void fail_marker(const char *reason)
{
    char p[MAX_PATH + 32];
    FILE *f;
    snprintf(p, sizeof p, "%sPJ64KVE_ERROR", gate_dir);
    f = fopen(p, "wb");
    if (f) { fprintf(f, "autostart: %s\n", reason); fclose(f); }
}

void autostart_note_dialog(void) { InterlockedExchange(&dialog_seen, 1); }

static HWND main_wnd;
static BOOL CALLBACK find_main(HWND h, LPARAM lp)
{
    DWORD pid;
    char title[128];
    (void)lp;
    GetWindowThreadProcessId(h, &pid);
    if (pid != GetCurrentProcessId() || !IsWindowVisible(h) || !GetMenu(h)) return TRUE;
    GetWindowTextA(h, title, sizeof title);
    if (strncmp(title, "Project64", 9) == 0) { main_wnd = h; return FALSE; }
    return TRUE;
}

static HWND list_wnd;
static BOOL CALLBACK find_list(HWND h, LPARAM lp)
{
    char cls[64];
    (void)lp;
    GetClassNameA(h, cls, sizeof cls);
    if (strcmp(cls, "SysListView32") == 0) { list_wnd = h; return FALSE; }
    return TRUE;
}

static int menu_id;          /* the Start NetPlay command */
static HMENU menu_h;
static int match_ci(const wchar_t *s, const wchar_t *needle)
{
    size_t n = wcslen(needle), i;
    for (i = 0; s[i]; i++)
        if (_wcsnicmp(s + i, needle, n) == 0) return 1;
    return 0;
}

static void walk(HMENU m, int depth)
{
    int i, n = GetMenuItemCount(m);
    for (i = 0; i < n; i++) {
        wchar_t w[256];
        char u[768];
        UINT id = GetMenuItemID(m, i);
        UINT st = GetMenuState(m, i, MF_BYPOSITION);
        HMENU sub = GetSubMenu(m, i);
        w[0] = 0;
        GetMenuStringW(m, i, w, 255, MF_BYPOSITION);
        WideCharToMultiByte(CP_UTF8, 0, w, -1, u, sizeof u, NULL, NULL);
        L("%*smenu[%d] id=%u state=0x%x %s%s", depth * 2, "", i, id, st == (UINT)-1 ? 0 : st, u, sub ? " >" : "");
        if (sub) walk(sub, depth + 1);
        else if (!menu_id && id && id != (UINT)-1 && match_ci(w, L"netplay") && !match_ci(w, L"end") && !match_ci(w, L"stop")) {
            menu_id = (int)id; menu_h = m;
        }
    }
}

static int menu_enabled(void)
{
    UINT st = GetMenuState(menu_h, (UINT)menu_id, MF_BYCOMMAND);
    return st != (UINT)-1 && !(st & (MF_GRAYED | MF_DISABLED));
}

static DWORD wait_ms = 90000; /* env PJ64KVE_AUTOSTART_WAIT (seconds) */

static DWORD WINAPI worker(LPVOID arg)
{
    DWORD t0 = GetTickCount();
    int attempt, mode = (int)(UINT_PTR)arg;
    int n = 0;
    L("autostart thread, mode=%d", mode);
    while (!main_wnd && GetTickCount() - t0 < wait_ms) {
        EnumWindows(find_main, 0);
        if (!main_wnd) Sleep(200);
    }
    if (!main_wnd) { L("FAIL no main window"); fail_marker("no main window"); return 1; }
    L("main window %p after %lu ms", (void *)main_wnd, GetTickCount() - t0);
    walk(GetMenu(main_wnd), 0);
    if (!menu_id) { L("FAIL no Start NetPlay menu item"); fail_marker("no Start NetPlay menu item"); return 1; }
    L("Start NetPlay id=%d", menu_id);
    if (mode == 2) return 0;
    for (attempt = 1; attempt <= 6 && !dialog_seen; attempt++) {
        DWORD t1 = GetTickCount();
        while (GetTickCount() - t0 < wait_ms) {
            list_wnd = NULL;
            EnumChildWindows(main_wnd, find_list, 0);
            if (list_wnd) {
                n = (int)SendMessageA(list_wnd, LVM_GETITEMCOUNT, 0, 0);
                if (n > 0) break;
            }
            Sleep(200);
        }
        if (n <= 0) { L("FAIL empty ROM list"); fail_marker("empty ROM list"); return 1; }
        L("attempt %d: ROM list has %d row(s)", attempt, n);
        {
            LVITEMA it;
            memset(&it, 0, sizeof it);
            it.stateMask = LVIS_SELECTED | LVIS_FOCUSED;
            it.state = LVIS_SELECTED | LVIS_FOCUSED;
            SendMessageA(list_wnd, LVM_SETITEMSTATE, 0, (LPARAM)&it);
        }
        for (t1 = GetTickCount(); !menu_enabled() && GetTickCount() - t1 < 5000;) Sleep(100);
        L("menu enabled=%d; posting WM_COMMAND %d", menu_enabled(), menu_id);
        PostMessageA(main_wnd, WM_COMMAND, MAKEWPARAM(menu_id, 0), 0);
        for (t1 = GetTickCount(); !dialog_seen && GetTickCount() - t1 < 8000;) Sleep(100);
    }
    L(dialog_seen ? "OK kailleraSelectServerDialog reached (attempts=%d)" : "FAIL dialog never reached (attempts=%d)", attempt - 1);
    if (!dialog_seen) fail_marker("kailleraSelectServerDialog never reached");
    if (dialog_seen) {
        /* PJ64KVE_LIMITER=on|off: force the "Limit FPS" menu check state once the game runs */
        char e[8];
        if (GetEnvironmentVariableA("PJ64KVE_LIMITER", e, sizeof e)) {
            int want = strcmp(e, "off") ? 1 : 0, i;
            for (i = 0; i < 10; i++) {
                UINT stt = GetMenuState(GetMenu(main_wnd), 40141, MF_BYCOMMAND);
                int have = stt != (UINT)-1 && (stt & MF_CHECKED) ? 1 : 0;
                L("Limit FPS check state=%d want=%d (menu state 0x%x)", have, want, stt);
                if (have == want) break;
                PostMessageA(main_wnd, WM_COMMAND, MAKEWPARAM(40141, 0), 0);
                Sleep(1500);
            }
        }
    }
    if (dialog_seen && frames_fn) {
        /* progress: game frames served so far, twice a second */
        int last = -1;
        for (;;) {
            int f = frames_fn();
            if (f != last) { L("frames %d", f); last = f; }
            Sleep(500);
        }
    }
    return 0;
}

void autostart_begin(const char *dir, int (*frames)(void))
{
    snprintf(gate_dir, sizeof gate_dir, "%s", dir ? dir : "");
    char env[16];
    int mode;
    HANDLE h;
    if (!GetEnvironmentVariableA("PJ64KVE_AUTOSTART", env, sizeof env)) return;
    mode = strcmp(env, "dump") == 0 ? 2 : (env[0] == '1' ? 1 : 0);
    if (!mode) return;
    if (GetEnvironmentVariableA("PJ64KVE_AUTOSTART_WAIT", env, sizeof env) && atoi(env) > 0) wait_ms = (DWORD)atoi(env) * 1000;
    frames_fn = frames;
    snprintf(logpath, sizeof logpath, "%sautostart.log", dir ? dir : "");
    logf = fopen(logpath, "ab");
    h = CreateThread(NULL, 0, worker, (LPVOID)(UINT_PTR)mode, 0, NULL);
    if (h) CloseHandle(h);
}
