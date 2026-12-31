// Build instead of client.c for attribution. The unguarded control below
// is only meaningful inside a single live burst with no concurrent writes.
#include "client.c"
#include <assert.h>
#ifdef NDEBUG
#error requires assertions
#endif

// Negative widths isolate the deadline check and cell load respectively.
// Width zero is the real scalar path. All read paths check every value.
uint64_t read_cost(int width, const uint64_t *ids, const uint64_t *expected,
                   unsigned n) {
  uint64_t out[KEYS];
  assert(n && width >= -2 && width <= (int)KEYS && live());
  uint64_t start = now();
  if (width == -2) {
    for (unsigned i = 0; i < n; ++i)
      assert(live());
  } else if (width == -1) {
    for (unsigned i = 0; i < n; ++i) {
      uint64_t index = ids[i] - base_id;
      assert(index < registry->count);
      Cell image = snapshot(&registry->cells[index]);
      assert((image & PRESENT) && image >> 64 == expected[i]);
    }
  } else if (!width) {
    for (unsigned i = 0; i < n; ++i) {
      uint64_t value;
      assert(get8(ids[i], &value) && value == expected[i]);
    }
  } else {
    assert(n % width == 0);
    for (unsigned i = 0; i < n; i += width) {
      assert(registered_read_many(ids + i, out, width));
      for (unsigned j = 0; j < width; j++)
        assert(out[j] == expected[i + j]);
    }
  }
  uint64_t elapsed = now() - start;
  assert(live());
  return elapsed;
}
