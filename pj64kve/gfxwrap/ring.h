/* Shared ring between PJ64KVEWrap.dll (producer, under Wine) and capture.py (consumer).
 * One file, mapped by both. All fields little-endian u32. Layout is mirrored in ../capture.py.
 *
 * file header (first 4096 bytes)
 *   0  magic 'PJRG' (0x47524A50)     4  nslots          8  slot_stride (bytes)
 *   12 prod  frames published        16 cons frames consumed
 *   20 closed (producer finished)    24 aborted (closed before the tape finished)
 *   28 waits (times the producer found the ring full)
 *   32 wait_ms total                 36 wait_ms max
 *   40 done  (consumer finished: the plugin may close the emulator)
 *   44 bad_layout (RDRAM not in the word-swapped layout)
 * slot i at 4096 + i*slot_stride; slot_stride = 4096 + 0x800000
 *   0  seq (frame number, = prod at publish)  4 stub_frame (stubFrameIndex())
 *   8  finished (stubFinished())              12 updates (UpdateScreen calls so far)
 *  4096.. RDRAM, 8 MB, host-order words (PJ64 "MemoryBswaped")
 */
#ifndef PJ64KVE_RING_H
#define PJ64KVE_RING_H
#define RING_MAGIC 0x47524A50u
#define RING_HDR 4096u
#define RING_RDRAM 0x800000u
#define RING_STRIDE (4096u + RING_RDRAM)
#define RING_OFF_MAGIC 0
#define RING_OFF_NSLOTS 4
#define RING_OFF_STRIDE 8
#define RING_OFF_PROD 12
#define RING_OFF_CONS 16
#define RING_OFF_CLOSED 20
#define RING_OFF_ABORTED 24
#define RING_OFF_WAITS 28
#define RING_OFF_WAITMS 32
#define RING_OFF_WAITMAX 36
#define RING_OFF_DONE 40
#define RING_OFF_BADLAYOUT 44
#endif
