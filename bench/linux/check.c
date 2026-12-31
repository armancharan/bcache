// Exercise mixed completion results with real nonblocking sockets.
#include "uring.c"
#include <assert.h>
#include <unistd.h>

int main(void) {
  alarm(5);
  int a[2], b[2];
  assert(!socketpair(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK, 0, a));
  assert(!socketpair(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK, 0, b));
  assert(!setenv("BC_RING", "7", 1));
  assert(!setenv("BC_WIDTH", "2", 1));
  char buf[BYTES] = {0};
  for (int j = 0; j < 100; j++) {
    assert(write(a[0], "abc", 3) == 3);
    int empty = bc_prepare(b[1]), ready = bc_prepare(a[1]);
    bc_receive();
    assert(bc_take(empty, buf, BYTES) == -EAGAIN);
    assert(bc_take(ready, buf, BYTES) == 3 && !memcmp(buf, "abc", 3));
    int one = bc_stage(a[1], "first", 5), two = bc_stage(b[1], "second", 6);
    bc_flush();
    assert(bc_sent(one) == 5 && bc_sent(two) == 6);
    assert(read(a[0], buf, BYTES) == 5 && !memcmp(buf, "first", 5));
    assert(read(b[0], buf, BYTES) == 6 && !memcmp(buf, "second", 6));
  }
  while (write(a[0], buf, BYTES) > 0) {
  }
  assert(errno == EAGAIN);
  int full = bc_stage(a[0], "x", 1);
  bc_flush();
  assert(bc_sent(full) == -EAGAIN);
  close(b[0]);
  int closed = bc_stage(b[1], "x", 1);
  bc_flush();
  assert(bc_sent(closed) == -EPIPE);
  io_uring_queue_exit(&ring);
}
