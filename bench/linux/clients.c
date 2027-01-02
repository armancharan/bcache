#ifdef NDEBUG
#error This benchmark requires assertions
#endif
// One blocking caller per socket, with no ordering across connections.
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
static pthread_barrier_t gate;
static int port, n;
static uint64_t *times;
static uint64_t now(void) {
  struct timespec t;
  assert(!clock_gettime(CLOCK_MONOTONIC, &t));
  return t.tv_sec * 1000000000ull + t.tv_nsec;
}
typedef struct {
#ifdef SYNC_FLOOR
  char request[2048], reply[128];
#else
  char request[96], reply[32];
#endif
  int len, want;
} Op;
static void exchange(int fd, Op *op) {
  char buf[sizeof op->reply];
  assert(send(fd, op->request, op->len, MSG_NOSIGNAL) == op->len);
  assert(recv(fd, buf, op->want, MSG_WAITALL) == op->want);
  assert(!memcmp(buf, op->reply, op->want));
}
static void *client(void *arg) {
  int id = (intptr_t)arg;
  struct sockaddr_in a = {.sin_family = AF_INET,
                          .sin_addr.s_addr = htonl(INADDR_LOOPBACK),
                          .sin_port = htons(port)};
  int fd = socket(AF_INET, SOCK_STREAM, 0), one = 1;
  assert(!connect(fd, (struct sockaddr *)&a, sizeof a));
  assert(!setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one));
  Op *ops = calloc(n + 2, sizeof(Op));
  unsigned v = id;
  for (int j = -1; j <= n; j++) {
    Op *o = &ops[j + 1];
#ifdef SYNC_FLOOR
    // Sixteen changing values per connection. Check the first after timing.
    if (j < n) {
      v++;
      for (int k = 0; k < 16; k++) {
        o->len += sprintf(o->request + o->len,
                          "*3\r\n$3\r\nSET\r\n$12\r\nkey:%08d\r\n$64\r\n%064x\r\n",
                          id * 16 + k, v);
        o->want += sprintf(o->reply + o->want, "+OK\r\n");
      }
    } else {
      o->len = sprintf(o->request, "*2\r\n$3\r\nGET\r\n$12\r\nkey:%08d\r\n", id * 16);
      o->want = sprintf(o->reply, "$64\r\n%064x\r\n", v);
    }
#else
    if (j < 0 || (j < n && ((j + id) & 1))) {
      v += 65537;
      o->len = sprintf(o->request,
                       "*3\r\n$3\r\nSET\r\n$12\r\nkey:%08d\r\n$8\r\n%08x\r\n",
                       id, v);
      o->want = sprintf(o->reply, "+OK\r\n");
    } else {
      o->len =
          sprintf(o->request, "*2\r\n$3\r\nGET\r\n$12\r\nkey:%08d\r\n", id);
      o->want = sprintf(o->reply, "$8\r\n%08x\r\n", v);
    }
#endif
  }
  exchange(fd, ops);
  uint64_t *row = times + id * (n + 2);
  pthread_barrier_wait(&gate);
  uint64_t start = now();
  row[n] = start;
  for (int j = 0; j < n; j++) {
    exchange(fd, ops + j + 1);
    uint64_t end = now();
    row[j] = end - start;
    start = end;
  }
  row[n + 1] = start;
  pthread_barrier_wait(&gate);
  exchange(fd, ops + n + 1);
  free(ops);
  close(fd);
  return NULL;
}
int main(int argc, char **argv) {
  assert(argc == 4);
  port = atoi(argv[1]);
  int clients = atoi(argv[2]);
  n = atoi(argv[3]);
  assert(clients > 0 && clients <= 512 && n > 0 && n <= 4096);
  alarm(30);
  times = calloc(clients * (n + 2), sizeof(*times));
  pthread_t t[512];
  assert(!pthread_barrier_init(&gate, NULL, clients));
  for (int i = 0; i < clients; i++)
    assert(!pthread_create(t + i, NULL, client, (void *)(intptr_t)i));
  for (int i = 0; i < clients; i++)
    assert(!pthread_join(t[i], NULL));
  assert(fwrite(times, sizeof(*times), clients * (n + 2), stdout) ==
         clients * (n + 2));
}
