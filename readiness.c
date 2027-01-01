// Keep the architecture-dependent epoll_event layout out of Blood.
#include <stdint.h>
#include <stddef.h>
#ifdef __linux__
#include <errno.h>
#include <sys/epoll.h>

int bc_ready_open(void) { return epoll_create1(EPOLL_CLOEXEC); }

int bc_ready_watch(int queue, int fd, uint32_t slot, int mask, int modify) {
    struct epoll_event ev = {.events = (uint32_t)mask, .data.u64 = slot};
    if (mask < 0) {
        int rc = epoll_ctl(queue, EPOLL_CTL_DEL, fd, NULL);
        return rc < 0 && errno == ENOENT ? 0 : rc;
    }
    if (epoll_ctl(queue, modify ? EPOLL_CTL_MOD : EPOLL_CTL_ADD, fd, &ev) == 0)
        return 0;
    if (!modify && errno == EEXIST)
        return epoll_ctl(queue, EPOLL_CTL_MOD, fd, &ev);
    return -1;
}

int bc_ready_wait(int queue, uint64_t *buf, size_t words, int ms) {
    // Reserve two words per event. Compact forward after the kernel returns.
    _Static_assert(sizeof(struct epoll_event) <= 16, "event too large");
    struct epoll_event *events = (void *)buf;
    int n = epoll_wait(queue, events, (int)(words/2), ms);
    if (n < 0) return errno == EINTR ? 0 : -1;
    for (int i = 0; i < n; ++i) {
        uint64_t value = (events[i].data.u64 << 16) | (events[i].events & 0xffff);
        __builtin_memcpy(buf+i, &value, sizeof value);
    }
    return n;
}
#else
int bc_ready_open(void) { return -1; }
int bc_ready_watch(int queue, int fd, uint32_t slot, int mask, int modify) { return -1; }
int bc_ready_wait(int queue, uint64_t *buf, size_t words, int ms) { return -1; }
#endif
