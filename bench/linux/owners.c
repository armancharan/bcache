// Plain GET/SET over one persistent connection per (caller, owner).
// Route by key inside the timed loop, with one request in flight per caller.
#define _GNU_SOURCE
#ifdef NDEBUG
#error assertions required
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

enum { MAX_WORKERS = 16, KEYS = 16 };
static int ports[MAX_WORKERS], cpus[MAX_WORKERS];
static unsigned workers, rounds, width, paired;
static uint64_t *times;
static pthread_barrier_t gate;

static uint64_t now(void) {
  struct timespec ts;
  assert(!clock_gettime(CLOCK_MONOTONIC, &ts));
  return ts.tv_sec * 1000000000ull + ts.tv_nsec;
}

// Redis slot ranges. The generated keys contain no braces.
static unsigned owner(const char *key) {
  if (workers == 1) return 0;
  uint16_t crc = 0;
  for (int j = 0; j < 12; ++j) {
    crc ^= (unsigned char)key[j] << 8;
    for (int k = 0; k < 8; ++k)
      crc = (crc << 1) ^ ((crc & 0x8000) ? 0x1021 : 0);
  }
  return (crc & 16383) * workers / 16384;
}

static int connect_to(unsigned shard) {
  struct sockaddr_in a = {.sin_family = AF_INET,
                          .sin_addr.s_addr = htonl(INADDR_LOOPBACK),
                          .sin_port = htons(ports[shard])};
  int fd = socket(AF_INET, SOCK_STREAM, 0), one = 1;
  assert(fd >= 0 && !connect(fd, (struct sockaddr *)&a, sizeof a));
  assert(!setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one));
  return fd;
}

typedef struct {
  char request[80], reply[24];
  unsigned length, want;
} Op;

static void exchange(int fd, const Op *op) {
  char got[24];
  assert(send(fd, op->request, op->length, MSG_NOSIGNAL) == op->length);
  assert(recv(fd, got, op->want, MSG_WAITALL) == op->want);
  assert(!memcmp(got, op->reply, op->want));
}

static void *run(void *arg) {
  unsigned id = (uintptr_t)arg;
  int fd[MAX_WORKERS];
  for (unsigned i = 0; i < workers; ++i) fd[i] = -1;
  char keys[KEYS][13];
  unsigned versions[KEYS] = {0};
  for (unsigned i = 0; i < width; ++i) {
    assert(snprintf(keys[i], 13, "key:%08u", id * width + i) == 12);
    unsigned shard = owner(keys[i]);
    if (paired) {
      cpu_set_t mask;
      CPU_ZERO(&mask);
      CPU_SET(cpus[shard], &mask);
      assert(!sched_setaffinity(0, sizeof mask, &mask));
    }
    if (fd[shard] < 0) fd[shard] = connect_to(shard);
    Op warm = {0};
    warm.length = sprintf(warm.request, "*2\r\n$3\r\nGET\r\n$12\r\n%s\r\n", keys[i]);
    warm.want = sprintf(warm.reply, "$8\r\n00000000\r\n");
    exchange(fd[shard], &warm);
  }

  Op *ops = calloc(rounds, sizeof(Op));
  assert(ops);
  uint32_t rng = id + 1;
  for (unsigned i = 0; i < rounds; ++i) {
    rng = rng * 1664525u + 1013904223u;
    unsigned k = (rng >> 28) % width;
    Op *op = ops + i;
    if ((i + id) & 1) {
      versions[k] = (id << 16) | (i + 1);
      op->length = sprintf(op->request, "*3\r\n$3\r\nSET\r\n$12\r\n%s\r\n$8\r\n%08x\r\n",
                           keys[k], versions[k]);
      op->want = sprintf(op->reply, "+OK\r\n");
    } else {
      op->length = sprintf(op->request, "*2\r\n$3\r\nGET\r\n$12\r\n%s\r\n", keys[k]);
      op->want = sprintf(op->reply, "$8\r\n%08x\r\n", versions[k]);
    }
  }
  uint64_t *row = times + id * (rounds + 2);
  pthread_barrier_wait(&gate);
  uint64_t start = now();
  row[rounds] = start;
  for (unsigned i = 0; i < rounds; ++i) {
    exchange(fd[owner(ops[i].request + 18)], &ops[i]);
    uint64_t end = now();
    row[i] = end - start;
    start = end;
  }
  row[rounds + 1] = start;
  pthread_barrier_wait(&gate);
  for (unsigned i = 0; i < workers; ++i)
    if (fd[i] >= 0) close(fd[i]);
  free(ops);
  return NULL;
}

int main(int argc, char **argv) {
  assert(argc >= 6);
  unsigned clients = atoi(argv[1]);
  rounds = atoi(argv[2]);
  width = atoi(argv[3]);
  paired = atoi(argv[4]);
  workers = argc - 5;
  assert(clients && clients <= 512 && rounds && rounds <= 4096);
  assert((width == 1 || width == KEYS) && (!paired || width == 1));
  assert(workers <= MAX_WORKERS);
  for (unsigned i = 0; i < workers; ++i) {
    assert(sscanf(argv[i+5], "%d:%d", ports+i, cpus+i) == 2);
    assert(ports[i] > 0 && ports[i] <= 65535 && (unsigned)cpus[i] < CPU_SETSIZE);
  }
  alarm(30);
  times = calloc(clients * (rounds + 2), sizeof(uint64_t));
  assert(times);
  pthread_t threads[512];
  assert(!pthread_barrier_init(&gate, NULL, clients));
  for (unsigned i = 0; i < clients; ++i)
    assert(!pthread_create(threads+i, NULL, run, (void *)(uintptr_t)i));
  for (unsigned i = 0; i < clients; ++i)
    assert(!pthread_join(threads[i], NULL));
  assert(fwrite(times, sizeof(uint64_t), clients * (rounds + 2), stdout) == clients * (rounds + 2));
  free(times);
}
