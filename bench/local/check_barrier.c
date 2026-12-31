// Force errors without depending on kernel buffer sizes or timing.
#include <assert.h>
#include <dispatch/dispatch.h>
#include <errno.h>
#include <string.h>
#include <unistd.h>

static dispatch_semaphore_t entered, resume;
static ssize_t scripted(int fd, const void *buf, size_t len) {
  assert(len == 5 && !memcmp(buf, "abcde", 5));
  if (fd == 1) {
    dispatch_semaphore_signal(entered);
    dispatch_semaphore_wait(resume, DISPATCH_TIME_FOREVER);
  }
  if (fd == 3)
    return 2;
  if (fd == 4) {
    errno = EAGAIN;
    return -1;
  }
  return len;
}
#define write scripted
#include "barrier.c"
#undef write

int main(void) {
  alarm(10);
  int q = kqueue();
  assert(q >= 0);
  assert(!setenv("BC_WRITER", "102", 1));
  entered = dispatch_semaphore_create(0);
  resume = dispatch_semaphore_create(0);
  char tail[128];
  // One worker stops on the second record in the same group.
  char source[] = "abcde";
  assert(bc_ship(q, 2, 124, 2, source, 5));
  source[0] = 'X';
  assert(bc_ship(q, 1, 123, 1, "abcde", 5));
  dispatch_semaphore_wait(entered, DISPATCH_TIME_FOREVER);
  // A whole-round wait here would deadlock until the alarm.
  assert(bc_reclaim(2, tail, sizeof tail) == 5 * 256);
  assert(bc_ship(q, 2, 125, 2, "abcde", 5));
  dispatch_semaphore_signal(resume);
  assert(bc_reclaim(1, tail, sizeof tail) == 5 * 256);
  // Reclamation also submits a partially filled group.
  assert(bc_reclaim(2, tail, sizeof tail) == 5 * 256);
  for (int fd = 3; fd <= 4; fd++) {
    assert(bc_ship(q, 1, 123, fd, "abcde", 5));
    bc_submit();
    struct kevent64_s ev;
    struct timespec timeout = {1, 0};
    assert(kevent64(q, NULL, 0, &ev, 1, 0, &timeout) == 1);
    assert(ev.filter == EVFILT_USER && ev.udata == 1 && ev.ident == 123);
    int n = bc_reclaim(1, tail, sizeof tail);
    if (fd == 3)
      assert(n == 2 * 256 + 3 && !memcmp(tail, "cde", 3));
    else
      assert(n == 5 && !memcmp(tail, "abcde", 5));
    assert(bc_reclaim(1, tail, sizeof tail) == -1);
  }
  assert(!bc_ship(q, LIMIT, 125, 2, "abcde", 5));
  close(q);
}
