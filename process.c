// Target properties, allocator maintenance and integration test measurements. The snapshot path
// already reads Linux smaps_rollup directly in unshared.blood.
#if defined(__linux__) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif
#include <stdint.h>
#include <stddef.h>
#include <limits.h>
#include <errno.h>
#include <stdlib.h>
#if defined(__linux__) && defined(__GLIBC__)
#include <malloc.h>
#endif

// Redis asks strtoull to parse the digits before a memory unit. Some
// C libraries set EINVAL for an empty digit string and others accept 0.
int32_t bc_process_empty_number(void) {
    int saved = errno;
    char *end;
    errno = 0;
    unsigned long long value = strtoull("", &end, 10);
    int accepts = value == 0 && errno != EINVAL && *end == 0;
    errno = saved;
    return accepts;
}

// Redis compares plain C chars when ordering bracket ranges.
int32_t bc_process_signed_char(void) { return CHAR_MIN < 0; }

// Explicit MEMORY PURGE only. Trimming may pause the event loop.
// The reply is OK even when no memory was released.
void bc_process_purge(void) {
#if defined(__linux__) && defined(__GLIBC__)
    (void)malloc_trim(0);
#endif
}

// One server per process. Enabling adjustment captures a baseline once,
// including when the inherited value is nonzero. Failed writes do not
// commit a new baseline or change the next child's target.
#include <unistd.h>
#ifdef __linux__
#include <fcntl.h>
#include <stdio.h>
static const char score_path[] = "/proc/self/oom_score_adj";
static int score_active, score_base;
static char child_score[16];
static size_t child_length;

static int read_score(int *result) {
    int fd = open(score_path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    char buf[32], *end;
    ssize_t n;
    do n = read(fd, buf, sizeof(buf)-1); while (n < 0 && errno == EINTR);
    close(fd);
    if (n <= 0) return -1;
    buf[n] = 0;
    long x = strtol(buf, &end, 10);
    if (end == buf || (*end != '\n' && *end != 0) || x < -1000 || x > 1000) return -1;
    *result = (int)x;
    return 0;
}

static int write_score(const char *text, size_t length) {
    int fd = open(score_path, O_WRONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    ssize_t n;
    do n = write(fd, text, length); while (n < 0 && errno == EINTR);
    close(fd);
    return n == (ssize_t)length ? 0 : -1;
}

static size_t score_text(char text[16], int value) {
    int clamped = value < -1000 ? -1000 : value > 1000 ? 1000 : value;
    return (size_t)snprintf(text, 16, "%d\n", clamped);
}
#endif

// Mode 0 restores, 1 is relative to the inherited value, 2 is absolute.
// All adjustments have already been checked to lie in [-2000, 2000].
int32_t bc_process_score(int32_t mode, int32_t server, int32_t child) {
#ifdef __linux__
    if (!mode && !score_active) return 0;
    int base = score_base;
    if (!score_active && read_score(&base)) return -1;
    int offset = mode == 1 ? base : 0;
    char text[16];
    size_t n = score_text(text, mode ? server + offset : base);
    if (write_score(text, n)) return -1;
    score_base = base;
    child_length = score_text(child_score, child + offset);
    score_active = mode != 0;
    return 0;
#else
    (void)server;
    (void)child;
    return mode ? -1 : 0;
#endif
}

// Prepare the text before fork. A child unable to adjust keeps the
// inherited score and still performs the requested work.
int32_t bc_process_fork(void) {
    pid_t pid = fork();
#ifdef __linux__
    if (pid == 0 && score_active && write_score(child_score, child_length)) {
        static const char warning[] = "Could not set child oom_score_adj.\n";
        (void)write(STDERR_FILENO, warning, sizeof(warning)-1);
    }
#endif
    return pid;
}

struct usage_sample { uint64_t resident, footprint, cpu_ns; };

#ifdef __APPLE__
#include <libproc.h>
#include <mach/mach_time.h>
#include <sys/resource.h>
int bc_process_sample(int pid, struct usage_sample *out) {
    struct rusage_info_v0 u;
    mach_timebase_info_data_t t;
    if (proc_pid_rusage(pid, RUSAGE_INFO_V0, (rusage_info_t *)&u) ||
        mach_timebase_info(&t) || !t.denom) return -1;
    out->resident = u.ri_resident_size;
    out->footprint = u.ri_phys_footprint;
    out->cpu_ns = (__uint128_t)(u.ri_user_time + u.ri_system_time) * t.numer / t.denom;
    return 0;
}
int bc_process_region(int pid, int flavor, uint64_t start, void *buf, size_t n) {
    return proc_pidinfo(pid, flavor, start, buf, (int)n);
}
#else
#include <stdio.h>
#include <errno.h>
#include <time.h>
int bc_process_sample(int pid, struct usage_sample *out) {
    char path[64], line[512];
    clockid_t clock;
    struct timespec ts;
    if (clock_getcpuclockid(pid, &clock) || clock_gettime(clock, &ts)) return -1;
    snprintf(path, sizeof path, "/proc/%d/smaps_rollup", pid);
    FILE *f = fopen(path, "r");
    if (!f) return -1;
    unsigned long long rss = 0, anon = 0, swap = 0;
    int fields = 0;
    while (fgets(line, sizeof line, f)) {
        if (sscanf(line, "Rss: %llu", &rss) == 1) fields |= 1;
        if (sscanf(line, "Anonymous: %llu", &anon) == 1) fields |= 2;
        if (sscanf(line, "Swap: %llu", &swap) == 1) fields |= 4;
    }
    int bad = ferror(f);
    fclose(f);
    if (bad || fields != 7) return -1;
    out->resident = rss * 1024;
    out->footprint = (anon + swap) * 1024;
    out->cpu_ns = (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
    return 0;
}
// The test linker retains the macOS-only branch even on Linux.
int bc_process_region(int pid, int flavor, uint64_t start, void *buf, size_t n) {
    (void)pid; (void)flavor; (void)start; (void)buf; (void)n;
    errno = ENOSYS;
    return -1;
}
#endif

// Start writeback of complete MiB ranges while a full copy is arriving.
// No WAIT flags. Only the final fdatasync and directory sync commit the copy.
int32_t bc_stage_writeback(int32_t fd, uint64_t before, uint64_t after) {
#if defined(__linux__) && defined(SYNC_FILE_RANGE_WRITE)
    const uint64_t step = 1024 * 1024;
    uint64_t start = before - before % step;
    uint64_t end = after - after % step;
    if (end > start && sync_file_range(fd, start, end - start, SYNC_FILE_RANGE_WRITE) < 0) {
        // Unsupported or sandboxed hints fall back to the ordinary final sync.
        if (errno != ENOSYS && errno != EINVAL && errno != EOPNOTSUPP &&
            errno != EPERM && errno != EACCES && errno != EINTR) return errno;
    }
#else
    (void)fd; (void)before; (void)after;
#endif
    return 0;
}
