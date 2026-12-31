// One outstanding GET. SCM_TIMESTAMPNS timestamps the incoming TCP reply
// in CLOCK_REALTIME, not the moment recvmsg returns to user space.
#include <arpa/inet.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static uint64_t ns(struct timespec ts) {
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}
static uint64_t now(clockid_t clock) {
    struct timespec t;
    if (clock_gettime(clock, &t)) abort();
    return ns(t);
}
struct sample { uint64_t elapsed, send, arrival, cpu, end; };

int main(int argc, char **argv) {
    if (argc != 3 && argc != 4) return 1;
    int n = atoi(argv[2]), fd = socket(AF_INET, SOCK_STREAM, 0), on = 1;
    struct sockaddr_in addr = {.sin_family = AF_INET, .sin_port = htons(atoi(argv[1])),
                               .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    if (n <= 0 || connect(fd, (void *)&addr, sizeof addr) ||
        setsockopt(fd, SOL_SOCKET, SO_TIMESTAMPNS, &on, sizeof on)) return 2;
    const char cmd[] = "*2\r\n$3\r\nGET\r\n$1\r\nk\r\n";
    const char reply[] = "$5\r\nready\r\n";
    char buf[sizeof reply - 1];
    struct iovec io = {buf, sizeof buf};
    struct sample *samples = calloc(n, sizeof *samples);
    if (!samples) return 3;
    for (int i = -500; i < n; i++) {
        if (i == 0 && argc == 4 && write(STDOUT_FILENO, "R", 1) != 1) return 9;
        union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(struct timespec))]; } control;
        struct msghdr msg = {.msg_iov=&io, .msg_iovlen=1, .msg_control=control.bytes,
                             .msg_controllen=sizeof control.bytes};
        uint64_t cpu = now(CLOCK_THREAD_CPUTIME_ID), start = now(CLOCK_MONOTONIC);
        uint64_t wall = now(CLOCK_REALTIME);
        if (send(fd, cmd, sizeof cmd - 1, 0) != sizeof cmd - 1) return 4;
        uint64_t sent = now(CLOCK_MONOTONIC);
        if (recvmsg(fd, &msg, MSG_WAITALL) != sizeof buf) return 5;
        uint64_t wall_end = now(CLOCK_REALTIME);
        uint64_t end = now(CLOCK_MONOTONIC), used = now(CLOCK_THREAD_CPUTIME_ID)-cpu;
        if (memcmp(buf, reply, sizeof buf)) return 6;
        struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
        if (!c || c->cmsg_level != SOL_SOCKET || c->cmsg_type != SCM_TIMESTAMPNS ||
            c->cmsg_len != CMSG_LEN(sizeof(struct timespec))) return 7;
        struct timespec received;
        memcpy(&received, CMSG_DATA(c), sizeof received);
        uint64_t stamp = ns(received);
        // A VM wall-clock adjustment can invalidate the split. Never drop
        // a latency sample or treat an invalid split as zero scheduling time.
        uint64_t pre = stamp >= wall && stamp <= wall_end && wall_end-wall <= end-start
                       ? stamp-wall : UINT64_MAX;
        if (i >= 0) samples[i] = (struct sample){end-start, sent-start, pre, used, end};
    }
    close(fd);
    return fwrite(samples, sizeof *samples, n, stdout) == (size_t)n ? 0 : 8;
}
