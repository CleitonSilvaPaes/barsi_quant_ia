CC ?= cc
CFLAGS ?= -O2 -std=c11 -Wall -Wextra -Werror
build/libbarsi_core.so: c/barsi_core.c c/barsi_core.h
	mkdir -p build
	$(CC) $(CFLAGS) -fPIC -shared -o $@ c/barsi_core.c -lm
test: build/libbarsi_core.so
	$(CC) $(CFLAGS) -o build/test_core c/test_core.c -Lbuild -lbarsi_core -lm -Wl,-rpath,'$$ORIGIN'
	./build/test_core
