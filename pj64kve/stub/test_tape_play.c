/* Usage: test_tape_play <tape> <expected>
 * expected (written by Python from the tape): one line per event:
 *   V <hex>        values   (hex may be empty)
 *   C <hexnick> <hexmsg>
 *   D <hexnick> <player>
 */
#include "tape_play.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { char line[8192]; } L;
static L pending[4096];
static int npending;

static void tohex(const unsigned char *p, size_t n, char *out)
{
    size_t i;
    for (i = 0; i < n; i++) sprintf(out + 2 * i, "%02x", p[i]);
    out[2 * n] = 0;
}

static void on_chat(void *ud, const char *nick, const char *msg)
{
    char a[2048], b[4096];
    (void)ud;
    tohex((const unsigned char *)nick, strlen(nick), a);
    tohex((const unsigned char *)msg, strlen(msg), b);
    snprintf(pending[npending++].line, sizeof pending[0].line, "C %s %s", a, b);
}

static void on_drop(void *ud, const char *nick, int player)
{
    char a[2048];
    (void)ud;
    tohex((const unsigned char *)nick, strlen(nick), a);
    snprintf(pending[npending++].line, sizeof pending[0].line, "D %s %d", a, player);
}

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL: " __VA_ARGS__); fputc('\n', stderr); } } while (0)

int main(int argc, char **argv)
{
    tape_play st;
    FILE *ef;
    char *line = malloc(1 << 20);
    unsigned char buf[4096];
    int values = 0, events = 0, r;

    if (argc < 3) { fprintf(stderr, "usage\n"); return 2; }
    if (tape_play_open(&st, argv[1])) { fprintf(stderr, "open failed\n"); return 2; }
    ef = fopen(argv[2], "r");
    if (!ef) { fprintf(stderr, "no expected\n"); return 2; }
    st.on_chat = on_chat;
    st.on_drop = on_drop;

    /* Walk the expected list: leading C/D lines accumulate, then a V line
     * triggers one tape_play_next that must report exactly those. */
    {
        static char want[4096][2300];
        int nwant = 0;
        int nlast = 0, lastidx = -1;
        while (fgets(line, 1 << 20, ef)) {
            size_t n = strlen(line);
            while (n && (line[n - 1] == '\n' || line[n - 1] == '\r')) line[--n] = 0;
            events++;
            if (line[0] == 'C' || line[0] == 'D') {
                CHECK(nwant < 4096, "too many pending");
                snprintf(want[nwant++], sizeof want[0], "%s", line);
            } else if (line[0] == 'V') {
                const char *hex = line + 2;
                size_t hl = n > 2 ? n - 2 : 0, i;
                int j;
                npending = 0;
                r = tape_play_next(&st, buf, sizeof buf);
                CHECK(r == (int)(hl / 2), "values %d length %d != %zu", values, r, hl / 2);
                if (r >= 0 && (size_t)r == hl / 2) {
                    for (i = 0; i < hl / 2; i++) {
                        unsigned v;
                        sscanf(hex + 2 * i, "%2x", &v);
                        if (buf[i] != v) { CHECK(0, "values %d byte %zu differs", values, i); break; }
                    }
                }
                CHECK(npending == nwant, "values %d: %d chat/drop delivered, want %d", values, npending, nwant);
                for (j = 0; j < npending && j < nwant; j++)
                    CHECK(strcmp(pending[j].line, want[j]) == 0, "values %d: event %d mismatch", values, j);
                nwant = 0;
                if (tape_play_at_last_values(&st)) { nlast++; lastidx = values; }
                values++;
            }
        }
        CHECK(nlast == 1 && lastidx == values - 1, "at_last_values true %d times, last at %d of %d", nlast, lastidx, values);
        /* Trailing chat/drop after the last values event arrive with the end. */
        npending = 0;
        r = tape_play_next(&st, buf, sizeof buf);
        CHECK(r == TAPE_PLAY_END, "after last values got %d, want -1", r);
        CHECK(npending == nwant, "trailing: %d delivered, want %d", npending, nwant);
        CHECK(st.finished, "finished flag");
        r = tape_play_next(&st, buf, sizeof buf);
        CHECK(r == TAPE_PLAY_END, "repeat end got %d", r);
    }
    CHECK(st.frames == values, "frames %d != %d", st.frames, values);
    printf("events=%d values=%d chat/drop=%d player=%d num_players=%d game=%s final=%d\n",
           events, values, events - values, st.player, st.num_players, st.game_name, r);
    tape_play_close(&st);
    if (fails) { printf("FAILED (%d)\n", fails); return 1; }
    printf("PASS\n");
    return 0;
}
