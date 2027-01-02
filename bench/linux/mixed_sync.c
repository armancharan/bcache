// One outstanding command per connection. Record both monotonic timestamps
// so the harness can intersect individual exchanges with the sync trace.
#ifdef NDEBUG
#error This benchmark requires assertions
#endif
#include <arpa/inet.h>
#include <assert.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#define CLIENTS 50
static pthread_barrier_t gate;
static int port, writers, shared;
static uint64_t start, until;
static uint64_t now(void) {
  struct timespec t;
  assert(!clock_gettime(CLOCK_MONOTONIC, &t));
  return t.tv_sec * 1000000000ull + t.tv_nsec;
}
typedef struct {
  uint64_t *timestamps;
  int n;
} Run;
static Run runs[CLIENTS];
static void *thread(void *arg) {
  int i = (intptr_t)arg, wr = i < writers, one = 1;
  int key = wr || !shared ? i : i % writers;
  struct sockaddr_in a = {.sin_family = AF_INET,
                          .sin_addr.s_addr = htonl(INADDR_LOOPBACK),
                          .sin_port = htons(port)};
  int fd = socket(AF_INET, SOCK_STREAM, 0);
  assert(!connect(fd, (void *)&a, sizeof a));
  assert(!setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one));
  char msg[256], reply[128];
  int len = sprintf(msg, "*%d\r\n$3\r\n%s\r\n$12\r\nkey:%08d\r\n", wr ? 3 : 2,
                    wr ? "SET" : "GET", key);
  if (wr)
    len += sprintf(msg + len, "$64\r\n%064d\r\n", 0);
  unsigned ver = 0;
  Run *r = &runs[i];
  r->timestamps = calloc(1000000, sizeof(uint64_t));
  assert(r->timestamps);
  pthread_barrier_wait(&gate);
  if (!i) {
    start = now();
    until = start + 3000000000ull;
  }
  pthread_barrier_wait(&gate);
  while (now() < until) {
    if (wr) {
      sprintf(msg + len - 10, "%08x\r\n", ++ver);
    }
    uint64_t t = now();
    assert(send(fd, msg, len, MSG_NOSIGNAL) == len);
    int want = wr ? 5 : 71;
    assert(recv(fd, reply, want, MSG_WAITALL) == want);
    uint64_t e = now();
    if (wr)
      assert(!memcmp(reply, "+OK\r\n", 5));
    else {
      assert(!memcmp(reply, "$64\r\n", 5) && reply[69] == '\r' &&
             reply[70] == '\n');
      for (int j = 5; j < 61; j++)
        assert(reply[j] == '0');
      reply[69] = 0;
      char *end;
      assert(strspn(reply + 61, "0123456789abcdef") == 8);
      unsigned v = strtoul(reply + 61, &end, 16);
      assert(end == reply + 69 && v >= ver && (shared || !v));
      ver = v;
    }
    assert(r->n < 500000);
    r->timestamps[2 * r->n] = t;
    r->timestamps[2 * r->n + 1] = e;
    r->n++;
  }
  pthread_barrier_wait(&gate);
  close(fd);
  return NULL;
}
int main(int argc, char **argv) {
  assert(argc == 4);
  port = atoi(argv[1]);
  writers = atoi(argv[2]);
  shared = atoi(argv[3]);
  assert(writers > 0 && writers < CLIENTS);
  alarm(20);
  pthread_t t[CLIENTS];
  assert(!pthread_barrier_init(&gate, NULL, CLIENTS));
  for (int i = 0; i < CLIENTS; i++)
    assert(!pthread_create(t + i, NULL, thread, (void *)(intptr_t)i));
  for (int i = 0; i < CLIENTS; i++)
    assert(!pthread_join(t[i], NULL));
  for (int i = 0; i < CLIENTS; i++) {
    Run r = runs[i];
    assert(r.n > 0);
    assert(fwrite(&r.n, 4, 1, stdout) == 1);
    assert(fwrite(r.timestamps, 16, r.n, stdout) == (size_t)r.n);
    free(r.timestamps);
  }
}
