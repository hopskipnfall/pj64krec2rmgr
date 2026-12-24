// Writes a file over and over with WriteFileAtomically, for modetest.sh to read meanwhile.
//   modetest.exe FILE COUNT
#include <cstdio>
#include <cstdlib>

#include "atomicfile.h"

int main(int argc, char** argv)
{
    if (argc < 3) return 2;
    const int count = std::atoi(argv[2]);
    int failed = 0;
    for (int i = 0; i < count; i++)
        if (!WriteFileAtomically(argv[1], "mode=norender skipped=" + std::to_string(i) + " forwarded=0\n"))
            failed++;
    std::printf("writes=%d failed=%d\n", count, failed);
    return failed ? 1 : 0;
}
