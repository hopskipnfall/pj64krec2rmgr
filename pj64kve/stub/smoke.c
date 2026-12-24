/* Loads kailleraclient.dll and calls it in the order PJ64k does.
 * Usage: smoke.exe <tape> ; prints the number of values and the final result. */
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef int (WINAPI *fn_v)(void);
typedef int (WINAPI *fn_p)(void *);
typedef int (WINAPI *fn_pi)(void *, int);

struct infos {
    char *appName, *gameList;
    void *gameCallback, *chat, *dropped, *more;
};

static volatile LONG game_called, chats, drops;
static int WINAPI game_cb(char *g, int p, int n)
{
    printf("gameCallback: game_len=%d player=%d num_players=%d\n", (int)lstrlenA(g), p, n);
    InterlockedExchange(&game_called, 1);
    return 0;
}
static void WINAPI chat_cb(char *n, char *t) { (void)n; (void)t; InterlockedIncrement(&chats); }
static void WINAPI drop_cb(char *n, int p) { (void)n; (void)p; InterlockedIncrement(&drops); }
static int __cdecl game_cb_c(char *g, int p, int n) { return game_cb(g, p, n); }
static void __cdecl chat_cb_c(char *n, char *t) { chat_cb(n, t); }
static void __cdecl drop_cb_c(char *n, int p) { drop_cb(n, p); }

int main(int argc, char **argv)
{
    HMODULE h;
    char ver[64] = "", hdr[8192];
    unsigned char buf[256];
    int n = 0, r, i;
    struct infos inf = { "smoke", "Smash\0", game_cb, chat_cb, drop_cb, NULL };
    fn_p getver, setinfos, seldlg;
    fn_v init, shut, endgame;
    fn_pi modify;
    int (__cdecl *frameIndex)(void), (__cdecl *finished)(void);
    int (__cdecl *getHeader)(char *, int);
    const char *(__cdecl *tapePath)(void);

    if (argc < 2) return 2;
    if (argc > 2 && !strcmp(argv[2], "cdecl")) {
        inf.gameCallback = game_cb_c; inf.chat = chat_cb_c; inf.dropped = drop_cb_c;
        printf("callbacks: cdecl\n");
    } else printf("callbacks: stdcall\n");
    SetEnvironmentVariableA("PJ64KVE_TAPE", argv[1]);
    h = LoadLibraryA("kailleraclient.dll");
    if (!h) { printf("LoadLibrary failed %lu\n", GetLastError()); return 2; }
    getver = (fn_p)GetProcAddress(h, "_kailleraGetVersion@4");
    init = (fn_v)GetProcAddress(h, "_kailleraInit@0");
    setinfos = (fn_p)GetProcAddress(h, "_kailleraSetInfos@4");
    seldlg = (fn_p)GetProcAddress(h, "_kailleraSelectServerDialog@4");
    modify = (fn_pi)GetProcAddress(h, "_kailleraModifyPlayValues@8");
    endgame = (fn_v)GetProcAddress(h, "_kailleraEndGame@0");
    shut = (fn_v)GetProcAddress(h, "_kailleraShutdown@0");
    frameIndex = (void *)GetProcAddress(h, "stubFrameIndex");
    finished = (void *)GetProcAddress(h, "stubFinished");
    getHeader = (void *)GetProcAddress(h, "stubGetHeader");
    tapePath = (void *)GetProcAddress(h, "stubTapePath");
    if (!getver || !init || !setinfos || !seldlg || !modify || !endgame || !shut ||
        !frameIndex || !finished || !getHeader || !tapePath) { printf("missing export\n"); return 2; }
    /* also check undecorated names */
    if (!GetProcAddress(h, "kailleraModifyPlayValues") || !GetProcAddress(h, "kailleraInit")) {
        printf("missing undecorated export\n"); return 2; }

    getver(ver);
    init();
    setinfos(&inf);
    seldlg(NULL);
    for (i = 0; i < 500 && !game_called; i++) Sleep(10);
    if (!game_called) { printf("gameCallback never fired\n"); return 1; }
    printf("tape=%s header_len=%d\n", tapePath(), getHeader(hdr, sizeof hdr));
    for (;;) {
        r = modify(buf, 24);
        if (r < 0) break;
        n++;
    }
    printf("values=%d final=%d frameIndex=%d finished=%d chats=%ld drops=%ld\n",
           n, r, frameIndex(), finished(), (long)chats, (long)drops);
    endgame();
    shut();
    return 0;
}
