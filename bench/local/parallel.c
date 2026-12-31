// macOS loopback experiment only. One command executor with a single
// outstanding short reply per socket, no persistence or fork.
#include <dispatch/dispatch.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

enum { GROUP = 16, LIMIT = 512 };
typedef struct {
  int fd, len, sent;
  char bytes[128];
} Reply;
static Reply replies[LIMIT];
static unsigned count;
static int mode = -1;
static dispatch_queue_t writer;
static dispatch_group_t pending;

static void send_group(void *context) {
  Reply *r = context;
  for (int i = 0; i < GROUP; i++, r++)
    r->sent = write(r->fd, r->bytes, r->len);
}

int bc_ship(int fd, const char *p, size_t len) {
  if (mode < 0) {
    const char *trial = getenv("BC_WRITER");
    mode = !trial                     ? 0
           : !strcmp(trial, "serial") ? 1
           : !strcmp(trial, "async")  ? 2
                                      : 0;
    if (mode == 2) {
      writer = dispatch_queue_create("bench.writer", DISPATCH_QUEUE_SERIAL);
      pending = dispatch_group_create();
    }
  }
  if (!mode || len > sizeof replies[0].bytes || count == LIMIT)
    return -1;
  int ticket = count++;
  Reply *r = replies + ticket;
  r->fd = fd;
  r->len = len;
  r->sent = -1;
  memcpy(r->bytes, p, len);
  if (count % GROUP == 0) {
    Reply *start = replies + count - GROUP;
    if (mode == 1)
      send_group(start);
    else
      dispatch_group_async_f(pending, writer, start, send_group);
  }
  return ticket;
}

void bc_join(void) {
  if (pending && count >= GROUP)
    dispatch_group_wait(pending, DISPATCH_TIME_FOREVER);
}

// Results remain valid until the next round. Incomplete groups and failed
// writes use the usual server path. Never resend a partially written prefix.
void bc_finish(void) {
  bc_join();
  count = 0;
}

int bc_result(int ticket) { return replies[ticket].sent; }
