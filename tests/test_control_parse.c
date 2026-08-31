#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "control.h"

static void test_single_token(void) {
    char  line[] = "ping";
    char *argv[CTRL_MAX_ARGS];
    assert(ctrl_split(line, argv, CTRL_MAX_ARGS) == 1);
    assert(strcmp(argv[0], "ping") == 0);
}

static void test_multiple_tokens(void) {
    char  line[] = "log hidin on";
    char *argv[CTRL_MAX_ARGS];
    assert(ctrl_split(line, argv, CTRL_MAX_ARGS) == 3);
    assert(strcmp(argv[0], "log") == 0);
    assert(strcmp(argv[1], "hidin") == 0);
    assert(strcmp(argv[2], "on") == 0);
}

static void test_extra_whitespace_and_cr(void) {
    char  line[] = "  log   hidin\ton \r";
    char *argv[CTRL_MAX_ARGS];
    assert(ctrl_split(line, argv, CTRL_MAX_ARGS) == 3);
    assert(strcmp(argv[0], "log") == 0);
    assert(strcmp(argv[1], "hidin") == 0);
    assert(strcmp(argv[2], "on") == 0);
}

static void test_empty_line(void) {
    char  line[] = "   ";
    char *argv[CTRL_MAX_ARGS];
    assert(ctrl_split(line, argv, CTRL_MAX_ARGS) == 0);
}

static void test_truncates_at_max_argv(void) {
    char  line[] = "a b c d e f";
    char *argv[CTRL_MAX_ARGS];
    assert(ctrl_split(line, argv, CTRL_MAX_ARGS) == CTRL_MAX_ARGS);
    assert(strcmp(argv[0], "a") == 0);
    assert(strcmp(argv[1], "b") == 0);
    assert(strcmp(argv[2], "c") == 0);
    assert(strcmp(argv[3], "d") == 0);
}

int main(void) {
    test_single_token();
    test_multiple_tokens();
    test_extra_whitespace_and_cr();
    test_empty_line();
    test_truncates_at_max_argv();
    printf("control_parse: all tests passed\n");
    return 0;
}
