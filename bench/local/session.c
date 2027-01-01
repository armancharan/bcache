// Scalar only. Use the current client, mapping and server clock domain.
#include "client.c"
#include <assert.h>
#ifdef __linux__
#include <dlfcn.h>
static int (*vdso)(clockid_t, struct timespec *);
#endif
#ifdef NDEBUG
#error requires assertions
#endif

enum { BASE, RAW, NS, LATE, DIRECT };
int session_modes(void) {
#ifdef __linux__
  void *handle = dlopen("linux-vdso.so.1", RTLD_LOCAL | RTLD_NOW);
  if (handle)
    vdso = dlsym(handle, "__vdso_clock_gettime");
  if (handle && !vdso)
    vdso = dlsym(handle, "__kernel_clock_gettime");
  if (vdso)
    return DIRECT + 1;
#endif
  return DIRECT;
}

static inline int validate(int variant) {
  if (atomic_load(&q->active) != 2)
    return 0;
  uint64_t deadline = atomic_load(&q->until_ms);
#ifdef __linux__
  if (variant == DIRECT) {
    struct timespec ts;
    if (vdso(CLOCK_MONOTONIC, &ts))
      return 0;
    return before_ms_deadline((uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec, deadline);
  }
#endif
  return before_ms_deadline(clock_gettime_nsec_np(CLOCK_MONOTONIC), deadline);
}

static inline __attribute__((always_inline)) int read_one(int variant, uint64_t id, uint64_t *out) {
  if (variant == LATE)
    return get8(id, out);
  uint64_t index = id - base_id;
  if (!registry || index >= registry->count)
    return 0;
  if (variant == BASE && !live())
    return 0;
  if ((variant == NS || variant == DIRECT) && !validate(variant))
    return 0;
  Cell image = snapshot(&registry->cells[index]);
  if (!(image & PRESENT))
    return 0;
  *out = image >> 64;
  return 1;
}

static inline __attribute__((always_inline)) uint64_t time_scalar(int variant, unsigned n, const uint64_t *ids,
                               const uint64_t *expected) {
  uint64_t start = now();
  for (unsigned i = 0; i < n; i++) {
    uint64_t value;
    assert(read_one(variant, ids[i], &value) && value == expected[i]);
  }
  return now() - start;
}

uint64_t session_cost(int variant, unsigned n, const uint64_t *ids,
                      const uint64_t *expected) {
  assert(n && live());
  switch (variant) {
  case BASE: return time_scalar(BASE, n, ids, expected);
  case RAW: return time_scalar(RAW, n, ids, expected);
  case NS: return time_scalar(NS, n, ids, expected);
  case LATE: return time_scalar(LATE, n, ids, expected);
#ifdef __linux__
  case DIRECT: assert(vdso); return time_scalar(DIRECT, n, ids, expected);
#endif
  default: abort();
  }
}

// Negative control. A cached successful check followed by an arbitrary pause
// is indistinguishable from RAW if neither server nor producer ran meanwhile.
int session_hits(uint64_t id, uint64_t expected, int modes) {
  unsigned mask = 0;
  for (int i = 0; i < modes; ++i) {
    uint64_t value = 0;
    if (read_one(i, id, &value)) {
      assert(value == expected);
      mask |= 1u << i;
    }
  }
  return mask;
}

void check_boundary(void) {
  uint64_t limit = UINT64_MAX / 1000000;
  uint64_t times[] = {0, 1, 999999, 1000000, 1000001, limit * 1000000 - 1,
                      limit * 1000000, UINT64_MAX};
  uint64_t deadlines[] = {0, 1, 2, limit, limit + 1, UINT64_MAX};
  for (unsigned i = 0; i < sizeof times / sizeof *times; ++i)
    for (unsigned j = 0; j < sizeof deadlines / sizeof *deadlines; ++j)
      assert(before_ms_deadline(times[i], deadlines[j]) == (times[i] / 1000000 < deadlines[j]));
}

// The caller has invalidated this registered key. Time only detection,
// excluding any queue or TCP request that would resolve the miss.
uint64_t miss_cost(int late, uint64_t id, unsigned n) {
  assert(n && live() && id - base_id < registry->count);
  uint64_t value, start = now();
  if (late) {
    for (unsigned i = 0; i < n; i++)
      assert(!get8(id, &value));
  } else {
    for (unsigned i = 0; i < n; i++)
      assert(!read_one(BASE, id, &value));
  }
  uint64_t elapsed = now() - start;
  assert(live());
  return elapsed;
}
