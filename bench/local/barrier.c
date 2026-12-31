// macOS benchmark only. One executor owns staging, reclamation and close.
#include <dispatch/dispatch.h>
#include <errno.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <unistd.h>

enum { LIMIT = 1024, BUSY = -1, WAITING = -2 };
typedef struct Reply {
  struct Reply *next;
  uint64_t id;
  int queue, fd, len;
  _Atomic int result;
  char bytes[128];
} Reply;
static Reply slots[LIMIT], *head, *last;
static unsigned count, group, lanes, turn;
static dispatch_queue_t writers[4];
static dispatch_semaphore_t done;

static void send_group(void *ctx) {
  Reply *r = ctx;
  while (r) {
    Reply *next = r->next;
    ssize_t sent = write(r->fd, r->bytes, r->len);
    if (sent != r->len) {
      // Only short or failed writes need to wake an idle executor.
      // This one-shot hint is treated as writable, never as payload.
      struct kevent64_s event;
      uint64_t index = r - slots;
      EV_SET64(&event, r->id, EVFILT_USER, EV_ADD | EV_ONESHOT, NOTE_TRIGGER, 0,
               index, 0, 0);
      int rc;
      do {
        rc = kevent64(r->queue, &event, 1, NULL, 0, 0, NULL);
      } while (rc < 0 && errno == EINTR);
      if (rc < 0)
        abort();
      if (sent < 0)
        sent = 0;
    }
    // A positive result encodes bytes written plus one. Never touch
    // this record after publication, even to follow the link.
    if (atomic_exchange(&r->result, (int)sent + 1) == WAITING)
      dispatch_semaphore_signal(done);
    r = next;
  }
}

static _Atomic unsigned active;
static unsigned budget;
static void delegated(void *ctx) {
  send_group(ctx);
  atomic_fetch_sub(&active, 1);
}

void bc_submit(void) {
  if (!head)
    return;
  if (!budget)
    dispatch_async_f(writers[turn++ % lanes], head, send_group);
  else if (count < group || atomic_load(&active) >= budget)
    send_group(head);
  else {
    atomic_fetch_add(&active, 1);
    dispatch_async_f(writers[turn++ % lanes], head, delegated);
  }
  head = last = NULL;
  count = 0;
}

int bc_ship(int queue, uint64_t i, uint64_t id, int fd, const char *p,
            size_t len) {
  if (i >= LIMIT || !len || len > sizeof slots[0].bytes || queue < 0)
    return 0;
  if (!done) {
    int mode = getenv("BC_WRITER") ? atoi(getenv("BC_WRITER")) : 116;
    group = mode % 100;
    lanes = mode / 100 % 10;
    budget = mode / 1000;
    if (!group || !lanes || lanes > 4)
      return 0;
    done = dispatch_semaphore_create(0);
    for (unsigned j = 0; j < lanes; j++)
      writers[j] = dispatch_queue_create("bench.writer", DISPATCH_QUEUE_SERIAL);
  }
  Reply *r = slots + i;
  if (atomic_load(&r->result))
    abort();
  r->id = id;
  r->fd = fd;
  r->len = len;
  r->queue = queue;
  r->next = NULL;
  memcpy(r->bytes, p, len);
  atomic_store(&r->result, BUSY);
  if (last)
    last->next = r;
  else
    head = r;
  last = r;
  if (++count == group)
    bc_submit();
  return 1;
}

int bc_reclaim(uint64_t i, char *tail, size_t cap) {
  if (i >= LIMIT)
    return -1;
  Reply *r = slots + i;
  int n = atomic_load(&r->result);
  if (!n)
    return -1;
  if (n == BUSY) {
    bc_submit();
    // Only one executor can be waiting, and only the worker that
    // observes WAITING signals it. No check-then-sleep gap.
    if (atomic_compare_exchange_strong(&r->result, &n, WAITING)) {
      dispatch_semaphore_wait(done, DISPATCH_TIME_FOREVER);
      n = atomic_load(&r->result);
    }
  }
  int sent = n - 1, rest = r->len - sent;
  if (sent < 0 || (size_t)rest > cap)
    abort();
  if (rest)
    memcpy(tail, r->bytes + sent, rest);
  atomic_store(&r->result, 0);
  return sent * 256 + rest;
}
