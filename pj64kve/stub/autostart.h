#ifndef PJ64KVE_AUTOSTART_H
#define PJ64KVE_AUTOSTART_H
/* Starts netplay in Project64KVE without clicks: waits for the main window
 * and a populated ROM list, selects the first row, then posts WM_COMMAND for
 * the "Start NetPlay" menu item (found by text at run time).
 * Enabled by env PJ64KVE_AUTOSTART=1 (=dump: only log the menu tree).
 * Log: autostart.log next to the tape (or cwd). */
void autostart_begin(const char *log_dir_from_tape, int (*frames)(void));
/* Called by kailleraSelectServerDialog so the helper knows it worked. */
void autostart_note_dialog(void);
/* Debug: with env PJ64KVE_SHOT_EVERY=N, the game is held every N frames
 * (called from the values callback with the frame about to be served) while
 * an outside script takes a screenshot: creates gate_<frame>, waits up to 30 s
 * for gate_<frame>.done. Lets screenshots be compared at exact frames. */
void autostart_gate(int frame);
#endif
