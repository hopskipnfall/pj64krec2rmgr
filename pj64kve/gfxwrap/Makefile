# Wrapper video plugin: forwards to Jabo, copies RDRAM into a shared ring for ../capture.py.
#   make dll    PJ64KVEWrap.dll  (needs i686-w64-mingw32-g++-posix)
#   make modetest   modetest.exe (RENDER_MODE is replaced in one step, see modetest.sh)
#   make ringtest   ringtest.exe (Wine shared-mapping visibility test, see ring_visibility.sh)
WINCXX ?= i686-w64-mingw32-g++-posix
B := build
.PHONY: dll ringtest modetest clean
dll: $(B)/PJ64KVEWrap.dll
$(B)/PJ64KVEWrap.dll: gfxwrap.cpp gfxwrap.def ring.h atomicfile.h
	mkdir -p $(B)
	$(WINCXX) -std=c++20 -O2 -Wall -shared -static -o $@ gfxwrap.cpp gfxwrap.def
	cat gfxwrap.cpp gfxwrap.def ring.h atomicfile.h | sha256sum > $@.sources   # run_krec.py --sync compares this to find a stale build
modetest: $(B)/modetest.exe
$(B)/modetest.exe: modetest.cpp atomicfile.h
	mkdir -p $(B)
	$(WINCXX) -std=c++20 -O2 -Wall -static -o $@ modetest.cpp
ringtest: $(B)/ringtest.exe
$(B)/ringtest.exe: ringtest.c ring.h
	mkdir -p $(B)
	i686-w64-mingw32-gcc -O2 -o $@ ringtest.c
clean:
	rm -rf $(B)
