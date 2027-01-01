// Bounded, FIFO sliding window. One client thread, no per-batch allocation.
// The return value includes filling and draining the window.
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>

static uint64_t ticks(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return 0;
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static uint64_t measure(int fd, unsigned count, const char *requests, unsigned bytes,
                const char *expected, unsigned replies, unsigned depth,
                uint64_t *latency, uint64_t *first, unsigned step) {
    char buf[8192];
    uint64_t submitted[4];
    if (!count || !depth || depth > 4 || replies > sizeof buf || replies < 5 ||
        (first && depth != 1)) return 0;
    unsigned sent = 0;
    uint64_t begin = ticks();
    for (unsigned done = 0; done < count; done++) {
        while (sent < count && sent - done < depth) {
            submitted[sent % depth] = ticks();
            if (send(fd, requests + (size_t)sent * bytes, bytes, MSG_NOSIGNAL) != bytes)
                return 0;
            sent++;
        }
        uint64_t start = submitted[done % depth];
        unsigned off = 0;
        if (first) {
            if (recv(fd, buf, 5, MSG_WAITALL) != 5) return 0;
            first[done] = ticks() - start;
            off = 5;
        }
        if (recv(fd, buf + off, replies - off, MSG_WAITALL) != replies - off ||
            memcmp(buf, expected + (size_t)done * step, replies)) return 0;
        latency[done] = ticks() - start;
    }
    return ticks() - begin;
}

uint64_t window(int fd, unsigned count, const char *requests, unsigned bytes,
                const char *expected, unsigned replies, unsigned depth,
                uint64_t *latency, uint64_t *first) {
    return measure(fd, count, requests, bytes, expected, replies, depth, latency, first, 0);
}

// Separate expected reply per batch for mixed commands and binary GETs.
uint64_t trace(int fd, unsigned count, const char *requests, unsigned bytes,
               const char *expected, unsigned replies, uint64_t *latency) {
    return measure(fd, count, requests, bytes, expected, replies, 1, latency, NULL, replies);
}
