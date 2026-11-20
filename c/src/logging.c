#define _GNU_SOURCE
#include "logging.h"

#include <stdarg.h>
#include <stdio.h>
#include <time.h>

void food_log(const char *level, const char *fmt, ...) {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);

    struct tm tm_utc;
    gmtime_r(&ts.tv_sec, &tm_utc);

    char stamp[32];
    strftime(stamp, sizeof(stamp), "%Y-%m-%dT%H:%M:%S", &tm_utc);

    fprintf(stderr, "%s.%03ldZ level=%s ", stamp, ts.tv_nsec / 1000000L, level);

    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);

    fputc('\n', stderr);
    fflush(stderr);
}
