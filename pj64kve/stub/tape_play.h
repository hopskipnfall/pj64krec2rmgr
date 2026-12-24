/* Tape reader and playback state for the PJ64KVE stand-in Kaillera client.
 * Portable C, no Windows headers. Format: pj64kve/TAPE_FORMAT.md. */
#ifndef TAPE_PLAY_H
#define TAPE_PLAY_H

#include <stddef.h>

#define TAPE_PLAY_END   (-1)  /* tape finished */
#define TAPE_PLAY_ERROR (-2)  /* corrupt tape, or buf too small */

typedef struct tape_play {
    unsigned char *data;      /* whole file */
    size_t size;
    size_t pos;               /* next event offset */
    char *header;             /* header JSON, NUL terminated */
    size_t header_len;
    char game_name[256];      /* raw cp932 bytes, NUL terminated */
    int player;
    int num_players;
    int frames;               /* values events answered so far */
    int finished;
    /* Optional; called before the values event that follows them. */
    void (*on_chat)(void *ud, const char *nick, const char *msg);
    void (*on_drop)(void *ud, const char *nick, int player);
    void *ud;
} tape_play;

/* Returns 0 on success, -1 on failure (st left safe to close). */
int tape_play_open(tape_play *st, const char *path);
void tape_play_close(tape_play *st);

/* Delivers pending chat/drop events through the hooks, then copies the next
 * values event into buf. Returns its length (0 for a delay frame),
 * TAPE_PLAY_END after the last values event (trailing chat/drop events are
 * still delivered first), or TAPE_PLAY_ERROR. */
int tape_play_next(tape_play *st, void *buf, int cap);

/* 1 when no values event follows the current position (the last one has been served). */
int tape_play_at_last_values(const tape_play *st);

#endif
