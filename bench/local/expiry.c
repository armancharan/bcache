// Attribution only. Never expose a flag-only read to applications.
#include "client.c"
#include <assert.h>
#include <pthread.h>
#ifdef __linux__
#include <sys/timerfd.h>
static int timer_fd = -1;
#endif
#ifdef NDEBUG
#error requires assertions
#endif

// One immutable deadline and one worker per isolated test session.
static uint64_t cutoff;
static pthread_t worker;
static pthread_mutex_t gate = PTHREAD_MUTEX_INITIALIZER;
static _Atomic int permit;

static uint64_t mono(void) { return clock_gettime_nsec_np(CLOCK_MONOTONIC); }
static struct timespec split_ns(uint64_t ns) {
  return (struct timespec){ns / 1000000000, ns % 1000000000};
}

static void *expire(void *unused) {
  (void)unused;
#ifdef __linux__
  uint64_t events;
  ssize_t rc;
  do {
    rc = read(timer_fd, &events, sizeof events);
  } while (rc < 0 && errno == EINTR);
  assert(rc == sizeof events && events == 1);
#else
  for (;;) {
    uint64_t t = mono();
    if (t >= cutoff)
      break;
    struct timespec left = split_ns(cutoff - t);
    assert(!nanosleep(&left, NULL) || errno == EINTR);
  }
#endif
  // Holding this gate models descheduling just before publication.
  assert(!pthread_mutex_lock(&gate));
  atomic_store(&permit, 0);
  assert(!pthread_mutex_unlock(&gate));
  return NULL;
}

void arm_expiry(int delay) {
  assert(live());
  cutoff = atomic_load(&q->until_ms) * 1000000;
#ifdef __linux__
  timer_fd = timerfd_create(CLOCK_MONOTONIC, TFD_CLOEXEC);
  assert(timer_fd >= 0);
  struct itimerspec spec = {.it_value = split_ns(cutoff)};
  assert(!timerfd_settime(timer_fd, TFD_TIMER_ABSTIME, &spec, NULL));
#endif
  if (delay)
    assert(!pthread_mutex_lock(&gate));
  atomic_store(&permit, 1);
  assert(!pthread_create(&worker, NULL, expire, NULL));
}

void finish_expiry(int delay) {
  if (delay)
    assert(!pthread_mutex_unlock(&gate));
  assert(!pthread_join(worker, NULL));
  assert(!atomic_load(&permit));
#ifdef __linux__
  assert(!close(timer_fd));
  timer_fd = -1;
#endif
}

enum { CLOCKED, FLAG, TIMER };
static inline __attribute__((always_inline)) int lookup(
    int kind, uint64_t id, uint64_t *out) {
  if (kind == CLOCKED)
    return get8(id, out);
  uint64_t index = id - base_id;
  if (!registry || index >= registry->count || atomic_load(&q->active) != 2)
    return 0;
  Cell image = snapshot(&registry->cells[index]);
  if (!(image & PRESENT) || atomic_load(&q->active) != 2)
    return 0;
  if (kind == FLAG) {
    if (!atomic_load(&permit))
      return 0;
  } else {
#ifdef __linux__
    struct itimerspec left;
    if (timerfd_gettime(timer_fd, &left) ||
        !(left.it_value.tv_sec || left.it_value.tv_nsec))
      return 0;
#else
    abort();
#endif
  }
  *out = image >> 64;
  return 1;
}

static inline __attribute__((always_inline)) uint64_t timed_reads(
    int kind, const uint64_t *ids, const uint64_t *expected, unsigned n) {
  uint64_t start = now();
  for (unsigned i = 0; i < n; ++i) {
    uint64_t value;
    assert(lookup(kind, ids[i], &value) && value == expected[i]);
  }
  return now() - start;
}

uint64_t expiry_cost(int kind, const uint64_t *ids, const uint64_t *expected,
                     unsigned n) {
  assert(live());
  switch (kind) {
  case CLOCKED: return timed_reads(CLOCKED, ids, expected, n);
  case FLAG: return timed_reads(FLAG, ids, expected, n);
  case TIMER: return timed_reads(TIMER, ids, expected, n);
  default: abort();
  }
}

// Only the test observer spins, for the final millisecond. Confirm the
// deadline has passed BEFORE starting a brand new read, never mid-call.
uint64_t first_late(uint64_t id, uint64_t expected, int *accepted) {
  uint64_t value, t;
  if (!lookup(FLAG, id, &value) || value != expected || !live())
    return UINT64_MAX;
  while ((t = mono()) < cutoff) {
    if (cutoff - t > 1000000) {
      struct timespec wait = split_ns(cutoff - t - 1000000);
      assert(!nanosleep(&wait, NULL) || errno == EINTR);
    }
  }
  *accepted = lookup(FLAG, id, &value);
  if (*accepted && value != expected)
    return UINT64_MAX;
  *accepted |= get8(id, &value) << 1;
#ifdef __linux__
  *accepted |= lookup(TIMER, id, &value) << 2;
#endif
  return t - cutoff;
}
