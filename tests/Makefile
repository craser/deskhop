CC      ?= cc
CFLAGS  ?= -std=c11 -Wall -Wextra -Werror -g -I../src/include -I../src

BINARIES = test_log_ring test_control_parse test_drain_loop

.PHONY: all clean test
all: $(BINARIES)

test_log_ring: test_log_ring.c ../src/log_ring.c
	$(CC) $(CFLAGS) -o $@ $^

test_control_parse: test_control_parse.c ../src/control_parse.c
	$(CC) $(CFLAGS) -o $@ $^

test_drain_loop: test_drain_loop.c ../src/log_ring.c
	$(CC) $(CFLAGS) -o $@ $^

test: all
	@for b in $(BINARIES); do echo "--- $$b ---"; ./$$b || exit 1; done

clean:
	rm -f $(BINARIES)
