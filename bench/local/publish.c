// Standalone Apple silicon replay. Compile with -I pointing at the server
// checkout. A negative ID begins a trace. IDs 256..511 preload the
// corresponding key.
#include "queue.c"
#include <stdio.h>
static BytePool storage;
int main(void) {
  pool = &storage;
  registry = &pool->base;
  registry->count = 256;
  for (unsigned i = 0; i < 256; i++) {
    registry->names[i].len = 1;
    registry->names[i].bytes[0] = i;
  }
  if (!index_names())
    return 1;
  int id, n;
  unsigned char buf[4200] = {0};
  while (scanf("%d %d", &id, &n) == 2) {
    if (id == -1) {
      reset_cells();
      continue;
    }
    if (id < 0 || id >= 2 * KEYS || n < 0 || n > MAX_BYTES)
      return 1;
    int len = snprintf((char *)buf, 20, "$%d\r\n", n);
    memset(buf + len, 42, n);
    memcpy(buf + len + n, "\r\n", 2);
    unsigned char key = id % KEYS;
    uint64_t start = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    update_cell(&key, 1, buf, len + n + 2, 0);
    uint64_t elapsed = clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - start;
    if (id < KEYS)
      printf("%llu\n", (unsigned long long)elapsed);
  }
}
