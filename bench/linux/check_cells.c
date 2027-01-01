// Stress the actual client against a revoker, with no socket or scheduler
// assumptions. A reader must never accept a spliced or reordered value.
#include "bench/local/client.c"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>

#ifdef NDEBUG
#error assertions required
#endif
static Registry mapping;
static _Atomic unsigned started, done;
static uint64_t encode(unsigned i) { return ((uint64_t)~i << 32) | i; }

static void *observe(void *arg) {
  uint64_t value;
  unsigned prior = 0;
  assert(get8(1, &value) && value == encode(0));
  atomic_fetch_add(&started, 1);
  do {
    assert(get8(1, &value));
    unsigned i = value;
    assert(i >= prior && value == encode(i));
    prior = i;
  } while (!atomic_load(&done));
  assert(get8(1, &value) && value == encode(100000));
  return NULL;
}

int main(void) {
  q = &mapping.queue;
  registry = &mapping;
  registry->count = 1;
  base_id = 1;
  atomic_store(&q->active, 2);
  atomic_store(&q->until_ms, UINT64_MAX);
  atomic_store(&mapping.cells[0], 16 | OWNED);
  assert(set8(1, encode(0)));
  pthread_t readers[2];
  for (unsigned i = 0; i < 2; ++i)
    assert(!pthread_create(&readers[i], NULL, observe, NULL));
  while (atomic_load(&started) != 2) sched_yield();
  for (unsigned i = 1; i <= 100000; ++i) assert(set8(1, encode(i)));
  atomic_store(&done, 1);
  for (unsigned i = 0; i < 2; ++i) assert(!pthread_join(readers[i], NULL));
  uint64_t value;
  Cell last = atomic_exchange(&mapping.cells[0], 0);
  assert((last >> 64) == encode(100000));
  assert(!set8(1, 1) && !get8(1, &value));
  atomic_store(&mapping.cells[0], last);
  atomic_store(&q->until_ms, 0);
  assert(!set8(1, 1) && !get8(1, &value));
  puts("100000 publications, two readers, revocation and expiry passed");
}
