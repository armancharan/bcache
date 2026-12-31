// Exercise the server's actual frame selection with no idle turns or
// timer events. Compile separately from bcache on Apple silicon.
#include "queue.c"
#include <assert.h>
#include <stdio.h>

int main(void) {
  static WritePool mapping;
  writer = &mapping;
  pool = &writer->base;
  registry = &pool->base;
  registry->count = KEYS;
  mirror = 1;
  for (unsigned i = 0; i < KEYS; i++) {
    registry->names[i].len = 1;
    registry->names[i].bytes[0] = i;
  }
  assert(index_names());
  open_cells();
  for (unsigned i = 0; i < KEYS; i++)
    atomic_store(&registry->cells[i],
                 ((Cell)i << 64) | generation | OWNED | CHANGED | PRESENT);

  unsigned char frame[256], other[KEY_BYTES + 1] = {0};
  unsigned char seen[KEYS] = {0};
  unsigned first = 0;
  for (unsigned step = 0; step < KEYS; step++) {
    // Unregistered names, oversized keys, and repeated registered keys
    // interleaved with dependencies near the end of the pending list.
    unsigned char key = 255 - step / 4;
    unsigned len = step % 4 == 0 ? 2 : step % 4 == 1 ? sizeof other : 1;
    unsigned expected = len == 1 && !seen[key] ? key : first;
    int n = bc_shm_focus(frame, sizeof frame, len == 1 ? &key : other, len);
    assert(n > 0 && valid(frame, n));
    unsigned char prefix[] = "*3\r\n$3\r\nSET\r\n$1\r\n";
    assert(!memcmp(frame, prefix, sizeof prefix - 1));
    assert(frame[sizeof prefix - 1] == expected && !seen[expected]);
    uint64_t value;
    memcpy(&value, frame + n - 10, 8);
    assert(value == expected);
    seen[expected] = 1;
    while (first < KEYS && seen[first])
      first++;
  }
  assert(first == KEYS && !bc_shm_pending());
  assert(bc_shm_drain(frame, sizeof frame, 0, 0) == 0);
  puts("256 busy turns, all dependencies first, no duplicate or deferred "
       "writes");
}
