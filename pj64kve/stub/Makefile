# Native test (host gcc) and Windows DLL/smoke (needs i686-w64-mingw32-gcc).
CC      ?= cc
WINCC   = i686-w64-mingw32-gcc
WINCFLAGS = -O2 -Wall -Wextra -static-libgcc
# `make test KREC=your.krec` checks against a real Project64k krec; without it a small synthetic one is used.
KREC    ?=
TAPE_PY = $(CURDIR)/../tape.py
B       = build

.PHONY: test dll smoke clean
test: $(B)/test_tape_play $(B)/fixture.tape
	$(B)/test_tape_play $(B)/fixture.tape $(B)/fixture.expected

$(B):
	mkdir -p $(B)

.PHONY: $(B)/fixture.tape
$(B)/fixture.tape: | $(B)
	python3 -B fixture.py "$(KREC)" $(B)/fixture.tape $(B)/fixture.expected

$(B)/test_tape_play: test_tape_play.c tape_play.c tape_play.h | $(B)
	$(CC) -O1 -g -Wall -Wextra -o $@ test_tape_play.c tape_play.c

dll: $(B)/kailleraclient.dll
$(B)/kailleraclient.dll: kailleraclient.c autostart.c autostart.h tape_play.c tape_play.h kailleraclient.def | $(B)
	$(WINCC) $(WINCFLAGS) -shared -o $@ kailleraclient.c autostart.c tape_play.c kailleraclient.def -lcomctl32
	cat kailleraclient.c autostart.c autostart.h tape_play.c tape_play.h kailleraclient.def | sha256sum > $@.sources   # run_krec.py --sync compares this to find a stale build

smoke: $(B)/smoke.exe
$(B)/smoke.exe: smoke.c | $(B)
	$(WINCC) $(WINCFLAGS) -o $@ smoke.c

clean:
	rm -rf $(B)
