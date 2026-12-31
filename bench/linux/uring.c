// Single executor, loopback benchmark only. Every buffer remains owned
// by its operation until its CQE has been consumed.
#include <liburing.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { MAX = 512, BYTES = 128 };
typedef struct {
  int fd, result;
  unsigned len;
  char data[BYTES];
} Op;
static Op rx[MAX], tx[MAX];
static struct io_uring ring;
static int mode = -1, width, reads, writes;
static void run(Op *ops, int n) {
  int sending = ops == tx;
  for (int start = 0; start < n; start += width) {
    int count = n - start < width ? n - start : width;
    for (int j = start; j < start + count; j++) {
      Op *op = ops + j;
      struct io_uring_sqe *s = io_uring_get_sqe(&ring);
      if (!s)
        abort();
      if (sending)
        io_uring_prep_send(s, op->fd, op->data, op->len,
                           MSG_DONTWAIT | MSG_NOSIGNAL);
      else
        io_uring_prep_recv(s, op->fd, op->data, BYTES, MSG_DONTWAIT);
      io_uring_sqe_set_data(s, op);
    }
    // Fail the experiment on an ambiguous submission, never replay.
    int rc = io_uring_submit_and_wait(&ring, count);
    if (rc != count) {
      fprintf(stderr, "ring submit %d/%d\n", rc, count);
      abort();
    }
    struct io_uring_cqe *cqe;
    unsigned head, got = 0;
    io_uring_for_each_cqe(&ring, head, cqe) {
      Op *op = io_uring_cqe_get_data(cqe);
      op->result = cqe->res;
      got++;
    }
    if (got != count)
      abort();
    io_uring_cq_advance(&ring, got);
  }
}
static void init(void) {
  mode = getenv("BC_RING") ? atoi(getenv("BC_RING")) : 0;
  width = getenv("BC_WIDTH") ? atoi(getenv("BC_WIDTH")) : MAX;
  if (width < 1 || width > MAX)
    abort();
  unsigned flags =
      mode & 4 ? IORING_SETUP_SINGLE_ISSUER | IORING_SETUP_DEFER_TASKRUN : 0;
  if (mode && io_uring_queue_init(MAX, &ring, flags) < 0)
    abort();
}
int bc_stage(int fd, const char *data, size_t len) {
  if (mode < 0)
    init();
  if (!(mode & 1) || writes == MAX || len > BYTES)
    return -1;
  Op *op = tx + writes;
  op->fd = fd;
  op->len = len;
  memcpy(op->data, data, len);
  return writes++;
}
void bc_flush(void) {
  run(tx, writes);
  writes = 0;
}
int bc_sent(int ticket) { return tx[ticket].result; }

int bc_prepare(int fd) {
  if (mode < 0)
    init();
  if (!(mode & 2) || reads == MAX)
    return -1;
  rx[reads].fd = fd;
  return reads++;
}
void bc_receive(void) {
  run(rx, reads);
  reads = 0;
}
int bc_take(int ticket, char *buf, size_t size) {
  Op *op = rx + ticket;
  if (op->result > 0) {
    if ((size_t)op->result > size)
      abort();
    memcpy(buf, op->data, op->result);
  }
  return op->result;
}
