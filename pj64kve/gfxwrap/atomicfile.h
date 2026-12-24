/* Replace a small file in one step: a reader sees the old text or the new, never a part of either. */
#ifndef PJ64KVE_ATOMICFILE_H
#define PJ64KVE_ATOMICFILE_H
#include <windows.h>

#include <filesystem>
#include <fstream>
#include <string>

inline bool WriteFileAtomically(const std::filesystem::path& path, const std::string& text)
{
    std::filesystem::path tmp = path;
    tmp += ".tmp";
    {
        std::ofstream f(tmp, std::ios::trunc | std::ios::binary);
        f << text;
        if (!f.flush()) return false;
    }
    return MoveFileExW(tmp.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING) != 0;
}
#endif
