# Can a registered reader skip its clock check?

Keep the existing per-hit deadline check. A separate worker can leave a
valid-looking flag behind after the deadline. The experiment lives in
the benchmark client only. It does not change the standard client or
server, the mapping, or the previous scalar expiry checks.

## Why the worker fails

Consider two reads of the same unchanged, present cell. Pause the
server and the worker that can clear permission. One read starts just
before expiry, the other just after. A reader limited to session flags
and the cell sees identical inputs. Accepting both violates expiry.
Moving the worker's wake earlier still permits a scheduling gap spanning
both the wake and the deadline. Rejecting all such reads would give up
valid hits. A reader needs a fresh time observation or an independently
enforced operation that can distinguish those two cases.

The worker sleeps until the existing 500 ms session deadline. On Linux
it waits on a one-shot CLOCK_MONOTONIC timerfd armed with an absolute
deadline. On macOS it sleeps for the remaining time and rechecks the
monotonic clock on waking. It clears a client-local atomic flag once.
Only the benchmark observer attempts to spin for the last millisecond.
The worker and the server do no busy waiting for this experiment.

The second Linux candidate asks the kernel for the time remaining on
the same timer after taking the snapshot. A zero or failed query rejects
the value. This removes the explicit client clock call but still pays for
an authoritative per-read time query. See the [timerfd interface](https://man7.org/linux/man-pages/man2/timerfd_create.2.html).
The private descriptor stays open, with no rearming, until the worker
has joined. Each session gets a fresh worker and timer.

## Evidence

[Samples](expiry.csv) include 16 fresh sessions per host. Each session
runs a shuffled order of native scalar loops on an identical seeded trace
of 65,536 warm reads of 256 registered eight-byte values. Every reply
is verified. One lookup finishes before the next. Timings exclude setup,
thread creation, teardown, fallback and the expiry probe. The sleeping
worker exists during every timed variant, including the baseline. Compare
within a run, separately from [the earlier scalar trials](session.md).

Median block means in nanoseconds per individual GET. The final column
counts expired hits on the first flag probe with no forced worker delay.

| Host | Existing clock | Unsafe flag | Kernel remaining time | Late flag hits |
| --- | ---: | ---: | ---: | ---: |
| macOS M2 Pro | 22.01 | 2.04 | – | 5/12 |
| Linux ARM64 VM | 32.11 | 3.25 | 396.68 | 12/12 |
| Linux Xeon 6975P-C | 25.58 | 2.00 | 185.19 | 12/12 |

With publication deliberately delayed, the flag accepted 12/12 expired
reads across the hosts. The normal clock rejected 48/48 late probes.
The kernel remaining-time check rejected 32/32 on Linux but cost 7.2–12.4
times as much as the current clock check.

After timing, the driver stops the server with SIGSTOP and waits for
confirmation. It verifies the flag path still hits before expiry, then
checks the clock until at least the deadline. A new flag lookup starts
first, followed by the current client check and, on Linux, the timer
query. The probe lag is how late the observer started, not the worker's
delay. Four blocks per host deliberately prevent flag publication until
after the probe. The other twelve let the worker run normally. The driver
resumes the server and verifies the committed value over TCP.

The flag is an unsafe negative control. One accepted late value is enough
to reject it. The small samples do not estimate the frequency of stale
reads in an application. No finite sample proves a deadline guarantee.
These tests cover session expiry with a paused server, not crash recovery,
automatic authorization revocation or general key TTL semantics.

## Reproduce

Follow the disposable setup for [scalar validation](session.md) at
0c4c48c. Compile bench/local/expiry.c in place of session.c with
`-pthread` and no need for `-ldl`. Run `python3 bench/local/expiry.py`
with the same BIN and no assertion suppression. macOS and the LinuxKit
ARM64 VM shared one M2 Pro host. The [native Linux run](https://github.com/armancharan/bcache/actions/runs/53048735314)
uses the dispatched atomic load on x86-64. All timings are local shared
memory measurements. There is no Redis or TCP throughput comparison.

A separate [server-owned Linux experiment](../linux/lifetime.md) replaces the fixed session deadline with process lifetime for read-only clients.
