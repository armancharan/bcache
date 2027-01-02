// Linux benchmark only. Always run the real syscall. Delay its return
// only in the synthetic tmpfs experiments, after a successful sync.
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

typedef struct { uint64_t start, synced, end; } Span;
static struct {
  _Atomic uint64_t count;
  Span spans[65536];
} *logbook;
static int delay, stall;

__attribute__((constructor)) static void setup(void) {
  const char *fd = getenv("FLOOR_FD");
  if (!fd) return;
  logbook = mmap(NULL, sizeof *logbook, PROT_READ | PROT_WRITE, MAP_SHARED,
                 atoi(fd), 0);
  assert(logbook != MAP_FAILED);
  delay = getenv("FLOOR_DELAY") != NULL;
  stall = getenv("FLOOR_SPIKE") != NULL;
}

static uint64_t now(void) {
  struct timespec t;
  assert(!clock_gettime(CLOCK_MONOTONIC, &t));
  return t.tv_sec * 1000000000ull + t.tv_nsec;
}

int fdatasync(int fd) {
  if (!logbook) return syscall(SYS_fdatasync, fd);
  uint64_t start = now();
  if (syscall(SYS_fdatasync, fd)) return -1;
  uint64_t synced = now();
  uint64_t i = atomic_fetch_add(&logbook->count, 1);
  assert(i < 65536);
  if (delay) {
    uint64_t target = start + (stall && i % 250 == 249 ? 2250000 : 250000);
    struct timespec deadline = {target / 1000000000, target % 1000000000};
    int rc;
    do {
      rc = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &deadline, NULL);
    } while (rc == EINTR);
    assert(!rc);
  }
  logbook->spans[i] = (Span){start, synced, now()};
  return 0;
}
