// One poll loop. One outstanding pipeline per socket. Measure to the last OK.
#include <errno.h>
#include <poll.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>

enum { CLIENTS = 50, DEPTH = 256 };
// Python uses these same dimensions for the descriptor and sample arrays.
const unsigned service_clients = CLIENTS;
const unsigned service_depth = DEPTH;

static uint64_t ticks(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

uint64_t service(const int *fd, const char *data, unsigned bytes,
                 unsigned cycle, unsigned rounds, uint64_t *lat, unsigned *mid) {
    struct pollfd sockets[CLIENTS];
    uint64_t start[CLIENTS];
    unsigned done[CLIENTS] = {0}, off[CLIENTS] = {0}, completed = 0;
    char buf[DEPTH*5], reply[DEPTH*5];
    for (unsigned i = 0; i < DEPTH; i++) memcpy(reply+i*5, "+OK\r\n", 5);
    for (unsigned i = 0; i < CLIENTS; i++)
        sockets[i] = (struct pollfd){.fd=fd[i], .events=POLLOUT};
    uint64_t begin = ticks();
    while (completed < rounds * CLIENTS) {
        int n = poll(sockets, CLIENTS, 5000);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return 0;
        for (unsigned i = 0; i < CLIENTS; i++) {
            struct pollfd *p = &sockets[i];
            if (!p->revents) continue;
            if (!(p->revents & p->events)) return 0;
            ssize_t moved;
            if (p->events == POLLOUT) {
                if (!off[i]) start[i] = ticks();
                size_t batch = (done[i] % cycle) * CLIENTS + i;
                moved = send(p->fd, data + batch*bytes + off[i], bytes-off[i],
                             MSG_NOSIGNAL | MSG_DONTWAIT);
            } else {
                moved = recv(p->fd, buf, sizeof(buf)-off[i], MSG_DONTWAIT);
                if (moved > 0 && memcmp(buf, reply+off[i], moved)) return 0;
            }
            if (moved < 0 && (errno == EINTR || errno == EAGAIN)) continue;
            if (moved <= 0) return 0;
            off[i] += moved;
            if (p->events == POLLOUT && off[i] == bytes) {
                off[i] = 0;
                p->events = POLLIN;
            } else if (p->events == POLLIN && off[i] == sizeof(reply)) {
                lat[i*rounds + done[i]++] = ticks() - start[i];
                if (++completed == rounds*CLIENTS/2) memcpy(mid, done, sizeof(done));
                if (done[i] == rounds) p->fd = -1;
                p->events = POLLOUT;
                off[i] = 0;
            }
        }
    }
    return ticks() - begin;
}
