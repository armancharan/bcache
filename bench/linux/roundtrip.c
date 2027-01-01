// Controls for a single outstanding request. Link alongside point.c.
#include <stdint.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static uint64_t stamp(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return 0;
    return t.tv_sec*1000000000ull+t.tv_nsec;
}

// Match the client timer and validation without any socket work.
uint64_t local_cost(unsigned count, const char *expected, unsigned size,
                    char *copy) {
    uint64_t start = stamp(), last = start;
    for (unsigned i = 0; i < count; i++) {
        if (memcmp(copy+i*size, expected+i*size, size)) return 0;
        uint64_t t = stamp();
        if (!last || t < last) return 0;
        last = t;
    }
    return last-start;
}

// Adds a blocking readiness wait to the same fixed-width reply loop.
// Neither replay mode decodes RESP or performs a cache operation.
int ready_replay(int fd, unsigned count, unsigned width, const char *replies,
                 unsigned size) {
    char buf[65536];
    if (width > sizeof buf) return -1;
    int q = epoll_create1(EPOLL_CLOEXEC);
    if (q < 0) return -1;
    struct epoll_event ev = {.events=EPOLLIN, .data.fd=fd};
    int rc = epoll_ctl(q, EPOLL_CTL_ADD, fd, &ev);
    for (unsigned i = 0; !rc && i < count; i++) {
        if (epoll_wait(q, &ev, 1, 5000) != 1 ||
            recv(fd, buf, width, MSG_WAITALL) != width ||
            send(fd, replies+i*size, size, MSG_NOSIGNAL) != size)
            rc = -1;
    }
    close(q);
    return rc;
}
