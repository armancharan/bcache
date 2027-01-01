# Fifty clients writing over Linux TCP

## Overview

Keep the current scheduler. The earlier [short-run regression](codegen.md)
did not recur consistently. The larger runs below use 2,097,152 SETs
instead of 262,144 to reduce the impact of millisecond timing. Each
row shows median million SETs/s for 128-byte values at depth 256
with redis-benchmark.

| Trial | #56 | Current | Redis |
|---|---:|---:|---:|
| EPYC 9V45 discovery | 9.001 | 9.079 | 2.869 |
| EPYC 9V74 confirmation | 6.616 | 6.700 | 1.907 |
| ARM64 VM discovery | 7.437 | 7.037 | 1.755 |
| ARM64 VM confirmation | 7.437 | 7.437 | 1.756 |

The client costs matter. On the 9V45, the current server used 97.5 ns
of main-thread CPU per SET and the client used 112.1 ns per SET over
the subprocess lifetime. Their timing windows differ from the tool's
reported rate. A shared runner cannot isolate a small server regression
from client limits and scheduling noise. On 9V74 at depth 1, current
achieved 88,562 SETs/s against Redis at 90,519. At depth 16 those rates
were 1.248 and 1.092 million/s.

A separate fixed-quota test on the 9V74 removes key generation from
the timed loop. Medians across nine blocks follow. Rates are million
SETs/s, p99 is milliseconds per complete 256-command batch, and progress
shows median slowest and fastest client batch counts halfway through
plain SET. Compare within each column.

| Server | Plain | p99 | Progress | EX 3600 | EX p99 | Plain RSS MiB | EX RSS MiB |
|---|---:|---:|---:|---:|---:|---:|---:|
| #56 | 7.539 | 2.695 | 51–100 | 6.428 | 2.849 | 19.27 | 19.96 |
| Current | 7.485 | 2.699 | 51–101 | 6.412 | 2.979 | 19.27 | 19.84 |
| Early | 6.825 | 3.600 | 33–66 | 6.026 | 4.051 | 19.24 | 19.84 |
| Group | 7.136 | 3.474 | 35–70 | 6.071 | 4.157 | 19.27 | 19.83 |
| Refresh | 7.379 | 2.894 | 50–80 | 6.353 | 3.183 | 19.28 | 19.86 |
| Rolling | 6.818 | 3.534 | 61–66 | 6.039 | 3.947 | 19.29 | 19.89 |
| Redis | 1.893 | 9.244 | 63–65 | 1.340 | 12.811 | 24.48 | 26.93 |

- Current was 0.7% behind #56 on plain SET by ratio of medians.
  Each won at least four of nine blocks. Current already averaged
  one counted read and one write per batch in the median run.
- Rolling improved midpoint fairness but lost all nine plain throughput
  pairs to current. On ARM64 its redis-benchmark p99 rose from 2.063
  to 3.519 ms. Redis served clients more evenly than current.
- The single-client expiry gain is specific to shorter batches. On
  9V74 at depth 16 current reached 0.558 million/s versus 0.477 for
  #56 and won all five pairs. At depth 256 it reached 3.150 versus
  3.396 for #56. The 50-client expiry data show little separation
  between those builds.

## Problem

At depth 256 a client writes about 45 KiB of requests for 1,280 bytes of
SET replies. All 50 replies fit in the 64 KiB deferred buffer. Flushing
sooner could overlap new requests with execution. It could also let a
few clients get ahead. A readiness snapshot can miss clients still
sending their next batch.

## Solution

Test four Linux variants on #59 (same server as #58). Keep the existing
ordered write queue and backpressure handling in each.

- **Early** sends immediately after consuming at least 16 KiB of input.
- **Group** caps deferred replies at 8 KiB per group.
- **Refresh** checks readiness with zero timeout after the second turn
  if it consumed at least 16 KiB and more clients remain in the round.
  It uses the existing deduplicated list and skips shared-memory queues.
- **Rolling** combines group and refresh.

[Discovery run](https://github.com/armancharan/bcache/actions/runs/53130667839)
and [confirmation run](https://github.com/armancharan/bcache/actions/runs/53131070046)
used separate shared Ubuntu 24.04 x86-64 runners. The exact
[discovery](https://github.com/armancharan/bcache/tree/11d96d72fafac65aad892197ae79cd8e341c378d)
and [confirmation](https://github.com/armancharan/bcache/tree/f26c5cf9ecd20d83a580c4bcb50f1cee065d38c6)
trees include the trial patches and build commands in
`.github/workflows/service.yml`. Base is #56 (`a97c4e6`), current is
#59 (`56aa405`). The quota output label `bcache` maps to refresh.

## Notes

Blood 0.0.19 release builds with Clang 19, Redis 8.12.2, persistence
off, loopback TCP, client and server main threads pinned to separate
cores. Each block shuffles server order. Compare within a block on
one machine. The ARM64 Linux VM is a secondary check. Redis there
uses libc. These tests cover warm overwrites of 65,536 keys. They
do not measure a remote network, key churn or eviction.

- [redis-benchmark samples](service-clients.csv) use 50 clients, random
  16-byte keys and 128-byte values. Rates and p99 are the tool's CSV
  fields. Target counts can overshoot by up to one batch per client.
  The separate wall clock includes process startup. Discovery reset
  the I/O counters too late, so those columns are blank.
- [Fixed quota samples](service-quota.csv) use one poll loop and one
  outstanding batch per socket. Each client repeats 16 precomputed
  batches eight times, 256 SETs each, with random binary values and
  disjoint interleaved key sets. That fixes final values regardless
  of scheduling. Each run checks all 1,638,400 replies, SET count,
  database size, every value through another connection and 16 TTLs.
  EX 3600 tests renewal. It never waits an hour for expiry.
- Time runs from first poll through last reply. Batch p99 runs from
  the first send attempt through receipt of the last OK. At 3,200 of
  6,400 completed batches the ideal progress range is 64–64. This
  captures client and kernel scheduling too. It cannot prove absence
  of starvation. Linux schedstat covers main-thread CPU only. The
  idle sample lasts 250 ms. Process I/O counters include non-socket
  reads and writes. RSS is total resident memory after the timed run.
- [Single-client controls](service-cache.csv) use the existing cache
  traces with five blocks per machine. Both 50-client drivers use
  nine blocks on x86-64 and five on ARM64.

To rerun the fixed quota test from the repository root, place release
binaries named `base` and `current` there and put redis-server on PATH.
Build the existing client and overlap helpers as in the confirmation
workflow, then run

```sh
clang-19 -O3 -Wall -Wextra -Werror -fPIC -shared bench/linux/service.c -o service.so
PYTHONPATH=bench/local BLOCKS=9 python3 bench/linux/service.py base current
```
