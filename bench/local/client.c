#include <libproc.h>
#include <mach/mach_time.h>
#include <poll.h>
#include <stdint.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <time.h>
static uint64_t now(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
int usage(int pid, uint64_t *out) {
  struct rusage_info_v2 r;
  if (proc_pid_rusage(pid, RUSAGE_INFO_V2, (rusage_info_t *)&r))
    return -1;
  mach_timebase_info_data_t tb;
  mach_timebase_info(&tb);
  out[0] = (r.ri_user_time + r.ri_system_time) * tb.numer / tb.denom;
  out[1] = r.ri_phys_footprint;
  out[2] = r.ri_resident_size;
  return 0;
}
#include "queue.h"
#include <sys/mman.h>
#include <unistd.h>
static Queue *q;
#include <errno.h>
static int control, writer, mode;
static _Atomic unsigned probes;
void transport(int fd, int method) {
  writer = fd;
  mode = method;
}
unsigned waits(void) { return q->waits; }
unsigned socket_wakes(void) { return probes; }
static uint32_t delay = 5000;
static _Atomic unsigned wakes, errors;
void config(int fd, int spin_ns) {
  control = fd;
  delay = (uint32_t)spin_ns;
}
int wake_count(void) { return wakes; }
int failed(void) { return errors; }
int sleeping(void) { return atomic_load(&q->parked); }

int attach(int fd) {
  if (ftruncate(fd, sizeof(Queue)))
    return -1;
  q = mmap(NULL, sizeof(Queue), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
  if (q == MAP_FAILED)
    return -1;
  memset(q, 0, sizeof(Queue));
  return sizeof(Queue);
}
void detach(void) { munmap(q, sizeof(Queue)); }
void begin_run(int n, int cap, uint64_t owner) {
  q->owner = owner;
  wakes = errors = probes = 0;
  q->waits = 0;
  q->wake_version = mode ? NOTIFY_VERSION : WAKE_VERSION;
  q->spin_ns = delay;
  atomic_store(&q->parked, 0);
  q->clients = n;
  q->cap = cap;
  q->commands = q->groups = 0;
  atomic_store_explicit(&q->active, 1, memory_order_release);
}
static void ring(void) {
  ssize_t n;
  do {
    n = write(writer, "!", 1);
  } while (n < 0 && errno == EINTR);
  // A full pipe already contains a pending event.
  if (n != 1 && errno != EAGAIN)
    errors++;
}
void end_run(void) {
  atomic_store(&q->active, 0);
  if (mode && atomic_exchange(&q->parked, 0))
    ring();
}
int groups(void) { return q->groups; }
int commands(void) { return q->commands; }
static void submit(Mailbox *m, const char *data, int width) {
  memcpy(m->bytes, data, width);
  m->length = width;
  atomic_store_explicit(&m->state, 1, memory_order_seq_cst);
  if (delay != UINT32_MAX && atomic_load(&q->parked) &&
      atomic_exchange(&q->parked, 0)) {
    if (mode) {
      ring();
      wakes++;
      return;
    }
    probes++;
    // Only the producer that claimed a park sends a wake. The server
    // has already read the previous PING before publishing that park.
    char ack[7];
    if (send(control, "PING\r\n", 6, 0) != 6 ||
        recv(control, ack, 7, MSG_WAITALL) != 7 ||
        memcmp(ack, "+PONG\r\n", 7)) {
      errors++;
      return;
    }
    wakes++;
  }
}
int shared(int offset, int n, int rounds, char *req, int width, char *resp,
           int size, uint64_t *ns) {
  if (n <= 0 || offset < 0 || offset + n > LIMIT || width > PAYLOAD ||
      size > PAYLOAD)
    return 5;
  uint64_t start[n], limit = now() + 1000000000;
  int index[n], left = n;
  for (int i = 0; i < n; i++) {
    index[i] = i;
    start[i] = now();
    submit(&q->slots[offset + i], req + i * width, width);
  }
  while (left) {
    if (now() > limit)
      return 2;
    for (int i = 0; i < n; i++) {
      int j = index[i];
      if (j >= n * rounds)
        continue;
      Mailbox *m = &q->slots[offset + i];
      if (atomic_load_explicit(&m->state, memory_order_acquire) != 2)
        continue;
      ns[j] = now() - start[i];
      if (m->length != size || memcmp(m->bytes, resp + size * j, size))
        return 3;
      j += n;
      index[i] = j;
      if (j >= n * rounds) {
        left--;
        atomic_store_explicit(&m->state, 0, memory_order_release);
        continue;
      }
      start[i] = now();
      submit(m, req + j * width, width);
    }
  }
  return 0;
}
// Single producer example. The caller supplies a PAYLOAD-byte output buffer.
int one(const char *wire, int width, char *out) {
  if (width <= 0 || width > PAYLOAD)
    return -1;
  Mailbox *m = &q->slots[0];
  if (atomic_load_explicit(&m->state, memory_order_acquire) != 0)
    return -1;
  submit(m, wire, width);
  uint64_t deadline = now() + 1000000000;
  unsigned checks = 0;
  while (atomic_load_explicit(&m->state, memory_order_acquire) != 2)
    if ((++checks & 31) == 0 && now() > deadline)
      return -1;
  unsigned size = m->length;
  if (size > PAYLOAD)
    return -1;
  memcpy(out, m->bytes, size);
  atomic_store_explicit(&m->state, 0, memory_order_release);
  return (int)size;
}
