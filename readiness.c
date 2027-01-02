// Keep the architecture-dependent epoll_event layout out of Blood.
#include <stdint.h>
#include <stddef.h>
#ifdef __linux__
#include <errno.h>
#include <sys/epoll.h>
#include <signal.h>
#include <sys/signalfd.h>
#include <unistd.h>

// Installed once in the standalone server after daemonization. A signal
// remains readable even if it arrives immediately before the kernel wait.
// Children cannot consume pending signals directed at the server process.
int bc_ready_signals(void) {
    sigset_t set, old;
    sigemptyset(&set);
    sigaddset(&set, SIGINT);
    sigaddset(&set, SIGTERM);
    if (sigprocmask(SIG_BLOCK, &set, &old)) return -1;
    int fd = signalfd(-1, &set, SFD_NONBLOCK | SFD_CLOEXEC);
    if (fd < 0) {
        sigprocmask(SIG_SETMASK, &old, NULL);
        return -1;
    }
    // A background shell can leave SIGINT ignored across exec.
    signal(SIGINT, SIG_DFL);
    signal(SIGTERM, SIG_DFL);
    return fd;
}

int bc_ready_signal(int fd) {
    struct signalfd_siginfo info;
    return read(fd, &info, sizeof info) == sizeof info ? (int)info.ssi_signo : 0;
}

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
// One standalone server, one outstanding fdatasync. The worker never
// touches server memory. The main thread owns the fd until it consumes
// the result, including before rotation and shutdown.
#include <pthread.h>
#include <sys/eventfd.h>
#include <stdlib.h>

static int request, completion = -1;

static int post(int fd, uint64_t value) {
    int rc;
    do rc = eventfd_write(fd, value); while (rc && errno == EINTR);
    return rc;
}

static uint64_t receive(int fd) {
    uint64_t value;
    while (eventfd_read(fd, &value)) if (errno != EINTR) abort();
    return value;
}

static void *sync_loop(void *unused) {
    (void)unused;
    for (;;) {
        int fd = (int)(receive(request) - 1);
        int rc = fdatasync(fd) ? errno : 0;
        if (post(completion, (uint64_t)rc + 1)) abort();
    }
    return NULL;
}

int bc_ready_sync_open(void) {
    if (completion >= 0) return completion;
    request = eventfd(0, EFD_CLOEXEC);
    if (request < 0) return -1;
    completion = eventfd(0, EFD_CLOEXEC);
    if (completion >= 0) {
        pthread_t thread;
        pthread_attr_t attr;
        if (!pthread_attr_init(&attr)) {
            int ok = !pthread_attr_setstacksize(&attr, 128 * 1024) &&
                     !pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED) &&
                     !pthread_create(&thread, &attr, sync_loop, NULL);
            pthread_attr_destroy(&attr);
            if (ok) return completion;
        }
        close(completion);
        completion = -1;
    }
    close(request);
    return -1;
}

int bc_ready_sync_start(int fd) {
    return post(request, (uint64_t)fd + 1);
}

// Only read on readiness or when a synchronous barrier must join the job.
// Exactly one job can be outstanding, so eventfd never sums two results.
int bc_ready_sync_finish(void) {
    return (int)(receive(completion) - 1);
}
#else
int bc_ready_sync_open(void) { return -1; }
int bc_ready_sync_start(int fd) { return -1; }
int bc_ready_sync_finish(void) { return -1; }
int bc_ready_signals(void) { return -1; }
int bc_ready_signal(int fd) { return 0; }
int bc_ready_open(void) { return -1; }
int bc_ready_watch(int queue, int fd, uint32_t slot, int mask, int modify) { return -1; }
int bc_ready_wait(int queue, uint64_t *buf, size_t words, int ms) { return -1; }
#endif
