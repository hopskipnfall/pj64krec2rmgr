/* Wine shared-mapping visibility test: ringtest.exe RINGFILE  (file created by the Linux side). */
#include <windows.h>
#include <stdio.h>
#include "ring.h"
int main(int argc, char **argv)
{
    HANDLE f = CreateFileA(argv[1], GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) { printf("open failed %lu\n", GetLastError()); return 1; }
    DWORD n = *(DWORD*)"\x10\0\0\0";
    HANDLE m = CreateFileMappingA(f, NULL, PAGE_READWRITE, 0, RING_HDR + 16u * RING_STRIDE, NULL);
    unsigned char *p = m ? MapViewOfFile(m, FILE_MAP_ALL_ACCESS, 0, 0, 0) : NULL;
    if (!p) { printf("map failed %lu\n", GetLastError()); return 2; }
    printf("magic %08lx\n", *(DWORD*)p);
    for (DWORD i = 1; i <= 200; i++) {
        *(DWORD*)(p + RING_HDR + 5 * RING_STRIDE + RING_HDR + 0x1000) = i * 0x01010101u;   /* a word deep in slot 5's RDRAM */
        *(DWORD*)(p + RING_OFF_PROD) = i;
        Sleep(10);
    }
    (void)n;
    return 0;
}
