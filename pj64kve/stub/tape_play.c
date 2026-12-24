#include "tape_play.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static unsigned rd32(const unsigned char *p)
{
    return p[0] | (p[1] << 8) | ((unsigned)p[2] << 16) | ((unsigned)p[3] << 24);
}

/* Finds "key": in the flat header JSON and returns a pointer just past the colon. */
static const char *json_find(const char *json, const char *key)
{
    char pat[64];
    const char *p;
    snprintf(pat, sizeof pat, "\"%s\"", key);
    p = strstr(json, pat);
    if (!p) return NULL;
    p += strlen(pat);
    while (*p == ' ' || *p == ':') p++;
    return p;
}

static int hexval(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

int tape_play_open(tape_play *st, const char *path)
{
    FILE *f;
    long n;
    unsigned hl;
    const char *p;
    size_t i;

    memset(st, 0, sizeof *st);
    f = fopen(path, "rb");
    if (!f) return -1;
    if (fseek(f, 0, SEEK_END) || (n = ftell(f)) < 12 || fseek(f, 0, SEEK_SET)) {
        fclose(f);
        return -1;
    }
    st->data = malloc((size_t)n);
    if (!st->data || fread(st->data, 1, (size_t)n, f) != (size_t)n) {
        fclose(f);
        tape_play_close(st);
        return -1;
    }
    fclose(f);
    st->size = (size_t)n;
    if (memcmp(st->data, "PJTAPE01", 8) != 0) goto bad;
    hl = rd32(st->data + 8);
    if (hl > st->size - 12) goto bad;
    st->header_len = hl;
    st->header = malloc(hl + 1);
    if (!st->header) goto bad;
    memcpy(st->header, st->data + 12, hl);
    st->header[hl] = 0;
    st->pos = 12 + hl;

    p = json_find(st->header, "player");
    st->player = p ? atoi(p) : 1;
    p = json_find(st->header, "num_players");
    st->num_players = p ? atoi(p) : 1;
    p = json_find(st->header, "game_name");
    if (!p || *p != '"') goto bad;
    p++;
    for (i = 0; i + 1 < sizeof st->game_name; ) {
        int a = hexval(p[0]), b = a < 0 ? -1 : hexval(p[1]);
        if (a < 0 || b < 0) break;
        st->game_name[i++] = (char)(a * 16 + b);
        p += 2;
    }
    st->game_name[i] = 0;
    return 0;
bad:
    tape_play_close(st);
    return -1;
}

void tape_play_close(tape_play *st)
{
    free(st->data);
    free(st->header);
    st->data = NULL;
    st->header = NULL;
}

int tape_play_next(tape_play *st, void *buf, int cap)
{
    if (!st->data) return TAPE_PLAY_ERROR;
    for (;;) {
        unsigned char type;
        unsigned len;
        const unsigned char *pl;
        if (st->pos >= st->size) {
            st->finished = 1;
            return TAPE_PLAY_END;
        }
        if (st->size - st->pos < 5) return TAPE_PLAY_ERROR;
        type = st->data[st->pos];
        len = rd32(st->data + st->pos + 1);
        if (len > st->size - st->pos - 5) return TAPE_PLAY_ERROR;
        pl = st->data + st->pos + 5;
        if (type == 1) {
            if ((long)len > cap) return TAPE_PLAY_ERROR; /* not consumed */
            if (len) memcpy(buf, pl, len);
            st->pos += 5 + len;
            st->frames++;
            return (int)len;
        } else if (type == 3 || type == 4) {
            const unsigned char *z = memchr(pl, 0, len);
            if (!z) return TAPE_PLAY_ERROR;
            if (type == 3) {
                /* msg is without terminator in the tape; copy to add one */
                size_t ml = len - (size_t)(z - pl) - 1;
                char *msg = malloc(ml + 1);
                if (!msg) return TAPE_PLAY_ERROR;
                memcpy(msg, z + 1, ml);
                msg[ml] = 0;
                if (st->on_chat) st->on_chat(st->ud, (const char *)pl, msg);
                free(msg);
            } else {
                if (z + 1 >= pl + len) return TAPE_PLAY_ERROR;
                if (st->on_drop) st->on_drop(st->ud, (const char *)pl, z[1]);
            }
            st->pos += 5 + len;
        } else {
            return TAPE_PLAY_ERROR;
        }
    }
}

int tape_play_at_last_values(const tape_play *st)
{
    size_t p = st->pos;
    if (!st->data || st->frames == 0) return 0;
    while (p + 5 <= st->size) {
        unsigned char type = st->data[p];
        unsigned len = rd32(st->data + p + 1);
        if (len > st->size - p - 5) return 0;
        if (type == 1) return 0;
        p += 5 + len;
    }
    return 1;
}
