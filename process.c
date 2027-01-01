// Target properties, allocator maintenance and integration test measurements. The snapshot path
// already reads Linux smaps_rollup directly in unshared.blood.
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
    errno = ENOSYS;
    return -1;
}
#endif
