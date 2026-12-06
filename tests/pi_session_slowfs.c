/* Linux-only disposable child interposer. Delay ONLY the owned activation fixture. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
static void delay(const char *path) {
    const char *on = getenv("OBSERVER_SLOW_OPEN"), *target = getenv("OBSERVER_MARKER");
    if (on && on[0] == '1' && target && strcmp(path, target) == 0) {
        static const char event[] = "OBSERVER_OWNED_PATH_OPEN\n";
        (void)write(STDERR_FILENO, event, sizeof(event) - 1);
        usleep(600000);
    }
}
int open64(const char *path, int flags, ...) {
    mode_t mode = 0;
    if (flags & O_CREAT) { va_list args; va_start(args, flags); mode = va_arg(args, int); va_end(args); }
    int (*real)(const char *, int, ...) = dlsym(RTLD_NEXT, "open64");
    delay(path); return real(path, flags, mode);
}
int open(const char *path, int flags, ...) {
    mode_t mode = 0;
    if (flags & O_CREAT) { va_list args; va_start(args, flags); mode = va_arg(args, int); va_end(args); }
    int (*real)(const char *, int, ...) = dlsym(RTLD_NEXT, "open");
    delay(path); return real(path, flags, mode);
}
