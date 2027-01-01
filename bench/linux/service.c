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

uint64_t service_ordered(const int *fd, const char *data, unsigned bytes,
                 unsigned cycle, unsigned rounds, uint64_t *lat, unsigned *mid,
                 unsigned first, unsigned limit, unsigned depth, int switching) {
    if (first >= limit || limit > CLIENTS || !depth || depth > DEPTH || !cycle) return 0;
    unsigned active = limit-first;
    size_t expected = depth*5;
    struct pollfd sockets[CLIENTS];
    uint64_t start[CLIENTS];
    unsigned done[CLIENTS] = {0}, off[CLIENTS] = {0}, completed = 0;
    char buf[DEPTH*5], reply[DEPTH*5];
    for (unsigned i = 0; i < DEPTH; i++) memcpy(reply+i*5, "+OK\r\n", 5);
    for (unsigned i = first; i < limit; i++)
        sockets[i] = (struct pollfd){.fd=fd[i], .events=POLLOUT};
    uint64_t begin = ticks();
    while (completed < rounds * active) {
        int n = poll(sockets+first, active, 5000);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return 0;
        for (unsigned i = first; i < limit; i++) {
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
                moved = recv(p->fd, buf, expected-off[i], MSG_DONTWAIT);
                if (moved > 0 && memcmp(buf, reply+off[i], moved)) return 0;
            }
            if (moved < 0 && (errno == EINTR || errno == EAGAIN)) continue;
            if (moved <= 0) return 0;
            off[i] += moved;
            if (p->events == POLLOUT && off[i] == bytes) {
                off[i] = 0;
                p->events = POLLIN;
            } else if (p->events == POLLIN && off[i] == expected) {
                lat[i*rounds + done[i]++] = ticks() - start[i];
                if (++completed == rounds*active/2)
                    memcpy(mid+first, done+first, active*sizeof(*done));
                if (done[i] == rounds) p->fd = -1;
                // Only advance to another socket after the entire reply.
                else if (switching) p->fd = fd[(done[i] % cycle)*CLIENTS+i];
                p->events = POLLOUT;
                off[i] = 0;
            }
        }
    }
    return ticks() - begin;
}

uint64_t service(const int *fd, const char *data, unsigned bytes,
                 unsigned cycle, unsigned rounds, uint64_t *lat, unsigned *mid) {
    return service_ordered(fd, data, bytes, cycle, rounds, lat, mid,
                           0, CLIENTS, DEPTH, 0);
}

// Diagnostic peer for floor.py only. The caller supplies frame boundaries
// and destination rows. This is neither a RESP parser nor a cache server.
int replay_set(const int *fd, unsigned bytes, unsigned cycle, unsigned rounds,
               unsigned mode, const char *sample, unsigned key, unsigned value,
               unsigned length, const uint16_t *rows, char *store, char *input) {
    struct pollfd sockets[CLIENTS];
    unsigned done[CLIENTS] = {0}, off[CLIENTS] = {0}, completed = 0;
    const unsigned width = bytes / DEPTH;
    if (bytes % DEPTH || !cycle || key + 16 > value || value + length > width)
        return -1;
    char reply[DEPTH*5];
    for (unsigned i = 0; i < DEPTH; i++) memcpy(reply+i*5, "+OK\r\n", 5);
    for (unsigned i = 0; i < CLIENTS; i++)
        sockets[i] = (struct pollfd){.fd=fd[i], .events=POLLIN};
    while (completed < rounds * CLIENTS) {
        int n = poll(sockets, CLIENTS, 5000);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return -1;
        for (unsigned i = 0; i < CLIENTS; i++) {
            struct pollfd *p = &sockets[i];
            if (!p->revents) continue;
            if (!(p->revents & p->events)) return -1;
            char *buf = input + (size_t)i*bytes;
            if (p->events == POLLIN) {
                ssize_t r = recv(p->fd, buf+off[i], bytes-off[i], MSG_DONTWAIT);
                if (r < 0 && (errno == EINTR || errno == EAGAIN)) continue;
                if (r <= 0) return -1;
                off[i] += r;
                if (off[i] < bytes) continue;
                size_t batch = (done[i] % cycle) * CLIENTS + i;
                for (unsigned j = 0; mode && j < DEPTH; j++) {
                    const char *f = buf + j*width;
                    if (memcmp(f, sample, key) ||
                        memcmp(f+key+16, sample+key+16, value-key-16) ||
                        memcmp(f+value+length, sample+value+length, width-value-length))
                        return -2;
                    if (mode >= 2)
                        memcpy(store + rows[batch*DEPTH+j]*length, f+value, length);
                    if (mode == 3) (void)ticks();
                    if (mode == 4 && j % 32 == 31)
                        for (unsigned k = 0; k < 32; k++) (void)ticks();
                }
                off[i] = 0;
                p->events = POLLOUT;
            }
            ssize_t w = send(p->fd, reply+off[i], sizeof(reply)-off[i],
                             MSG_NOSIGNAL | MSG_DONTWAIT);
            if (w < 0 && (errno == EINTR || errno == EAGAIN)) continue;
            if (w <= 0) return -1;
            off[i] += w;
            if (off[i] == sizeof(reply)) {
                completed++;
                if (++done[i] == rounds) p->fd = -1;
                off[i] = 0;
                p->events = POLLIN;
            }
        }
    }
    return 0;
}
