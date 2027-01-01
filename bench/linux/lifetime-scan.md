# First-touch write grants on Linux

## Overview

This follow-up to [selective draining](lifetime-drain.md) tests whether
a grant can close without visiting all 256 registered cells. One trusted
producer can choose keys dynamically. The standard build is unchanged.

## Problem

The previous server stamped every cell at open and exchanged every cell
at close. A primed writer also captured all 256 images. These scans made
a stale commit fail even if TCP restored the exact old value. Merely
listing keys after a successful commit loses writes if a producer dies
between the commit and listing its key.

## Solution

- Publish a non-repeating grant number once. Cache expectations lazily,
  clearing private hints once per new mapping. Direct reads are unchanged.
- On first use, snapshot the cell, announce the key in a four-word bitset,
  then validate the grant. The server closes the gate before exchanging
  those four words. Sequential consistency orders those operations. A
  successful validation puts the announcement before collection. Late
  announcements can cause harmless extra work on a later grant.
- The same 128-bit CAS commits the value and marks the cell owned and
  dirty. Repeated hinted writes use the last committed image. Close
  exchanges every announced cell, including uncommitted ones, with the
  closing version. A CAS that wins is included, and one that loses cannot
  recreate its expected image. TCP publication and reset retain that
  version even for missing keys. A transient direct miss can fall back
  to TCP during the exchange.
- Iterate bits in handle order to preserve selective draining. No writer
  lock, background polling or new per-key allocation. The ARM64 glibc
  mapping grew from 78,288 to 78,320 bytes. Rebuild both endpoints and
  start with a fresh mapping. Full invalidations still clear all cells.

## Notes

[First-touch trial on Xeon Platinum 8573C](https://github.com/armancharan/bcache/actions/runs/53054086711)
and M2 Pro LinuxKit VM. Arrows show medians over 31 blocks, from
unrestricted scan to first touch. Each server-only block averages 200
cache-hot calls including clock overhead. The cycle runs from acquiring
a primed grant through writing each listed key once and receiving one
verified competing GET. It excludes a subsequent check of all 256 values.

| Keys touched | x86 close ns | x86 cycle µs | ARM close ns | ARM cycle µs |
|---:|---:|---:|---:|---:|
| 0 | 2627 → 53 | 116 → 107 | 1636 → 63 | 234 → 213 |
| 1 | 2670 → 81 | 113 → 96 | 1646 → 78 | 253 → 221 |
| 16 | 2881 → 459 | 117 → 96 | 1856 → 357 | 233 → 236 |
| 256 | 6339 → 6403 | 102 → 110 | 4885 → 4857 | 252 → 246 |

For 65,536 random operations across 256 handles, x86 direct SET went
from 11.48 to 12.11 ns/op, slower in all 31 blocks. GET went from 2.38
to 2.36. ARM SET went from 12.88 to 12.82 and GET from 3.44 to 3.41.
First writes to all 256 keys on x86 cost 2.91 → 6.25 µs in the native
loop. Keep this dynamic variant experimental.

The first instrumented test incorrectly expected FLUSHDB to leave the
mirror populated after a subsequent TCP SET. The corrected test explicitly
refills and checks identical bytes before resuming a stopped first writer.
Both architectures passed suspension before announcement and after gate
validation, death at both points, post-CAS death, exact committed prefix
races, concurrent reads, expiry and stale handle rejection.

## Alternative for known write sets

[Declared grants on Xeon 6975P-C](https://github.com/armancharan/bcache/actions/runs/53054486327)
use lifetime-subset.patch independently. Request a set of handles once
before the PING. The server copies it in sorted order, so the next request
cannot alter revocation. Only those cells are opened, primed and closed.
Others remain readable and reject writes. Use an unrestricted grant if
the set is unknown or dense. An unused grant here reserves one key.
The mapping is 78,400 bytes on ARM and 78,336 on x86. The private
index reserves 512 bytes plus a count. Direct GET and SET code is unchanged.

| Declared keys | x86 close ns | x86 cycle µs | ARM close ns | ARM cycle µs |
|---:|---:|---:|---:|---:|
| 1 written | 1371 → 36 | 82 → 68 | 1863 → 67 | 363 → 451 |
| 16 written | 1509 → 247 | 72 → 75 | 1942 → 348 | 491 → 425 |
| 256 written | 3712 → 3709 | 80 → 83 | 4848 → 4830 | 471 → 665 |

One-key open fell from 3547 to 39 ns on x86. The competing GET alone
went from 41.94 to 24.20 µs, winning 21/31 blocks. ARM was noisy and
had no consistent one-key cycle gain (16/31 wins). Random access across
16 hot handles gave x86 SET 6.23 → 6.23 and GET 1.91 → 2.03 ns/op.
ARM SET was 12.05 → 11.94 and GET 4.47 → 4.49. Different CPUs and
working sets preclude comparing absolute times across experiments.
Use declared grants for further sparse testing. Neither trial establishes
an across-the-board latency win.

Both platforms rejected unauthorized and stale writes and passed tests
for staging another mask mid-grant, killing the producer, killing the
server, and rebinding. Recovery invalidates lost volatile state. Neither
variant persists data or automatically replays an uncertain commit.

## Reproduction

Use 5aee466 and the [handoff build](lifetime-drain.md) in separate clean
trees. Apply through lifetime-drain.patch, omit drain-controls.patch,
then apply exactly one of lifetime-scan.patch and lifetime-subset.patch.
Build the release server as before. Use the commands below for each
variant with PYTHONPATH=bench/local and BIN pointing to the release binary.
On ARM use the client flag -march=armv8.4-a. On x86 use the compiler
wrapper for the server and C check, and -mcx16 -DBC_DISPATCH_LOAD -latomic
for the client. Keep assertions enabled.

```sh
variant=scan # or subset
"$BLOOD_CC" -I. -O3 -pthread -Wall -Werror bench/linux/check_lifetime_$variant.c -o trial
./trial
client() {
  clang-19 -I. -O3 -Wall -Werror -pthread -shared -fPIC bench/linux/lifetime_$variant.c $CLIENT_FLAGS "$@" -o bench/local/client.dylib
}
client
python3 bench/linux/lifetime_$variant.py
python3 bench/linux/check_lifetime.py
client -DTEST_COMMIT_DEATH
python3 bench/linux/check_lifetime_set.py
if test "$variant" = scan; then python3 bench/linux/check_lifetime_scan.py; fi
```

[First-touch data](lifetime-scan.csv) and [declared data](lifetime-subset.csv)
record nanoseconds. Sparse 0 is the full control and 1 the candidate.
Server columns are totals for 200 opens and closes respectively, loops
are total SET then GET time, cycle columns are grant, native writes,
TCP GET and entire cycle. The randomized comparison uses a fresh server
per mode per block. These shared hosts do not establish production tails.
