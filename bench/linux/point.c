// Match handles.py with one blocking request per TCP round trip.
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>

static uint64_t now(void) {
  struct timespec t;
  if (clock_gettime(CLOCK_MONOTONIC, &t)) return 0;
  return t.tv_sec * 1000000000ull + t.tv_nsec;
}

int point(int fd, unsigned count, const char *requests, unsigned width,
          const char *expected, unsigned size, uint64_t *ns) {
  char response[32];
  if (size > sizeof response) return -1;
  uint64_t start = now();
  for (unsigned i = 0; i < count; ++i) {
    if (send(fd, requests + i * width, width, MSG_NOSIGNAL) != width ||
        recv(fd, response, size, MSG_WAITALL) != size ||
        memcmp(response, expected + i * size, size))
      return -1;
    uint64_t end = now();
    if (!start || end < start) return -1;
    ns[i] = end - start;
    start = end;
  }
  return 0;
}
