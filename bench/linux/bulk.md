# Bulk commands and pipelines over Linux TCP

## Overview

A [native AMD EPYC 9V45 comparison](https://github.com/armancharan/bcache/actions/runs/53055319812)
of c310307, candidate b8d59e2 and Redis 8.12.2 found the strongest
incremental gain on MSET. At 1,024 random updates, server main-thread
time per key fell from 106 to 67 ns and batch latency fell by a third.
It beat both controls in seven of seven blocks. Most of the pipelined
SET lead predates the change.

| 1,024 random keys | Redis µs | Before µs | Candidate µs | Redis / candidate | Candidate wins vs before | p99 µs before → candidate |
|---|---:|---:|---:|---:|---:|---:|
| MGET | 134.1 | 75.3 | 74.4 | 1.80× | 4/7 | 95 → 100 |
| MSET | 202.5 | 123.4 | 82.5 | 2.46× | 7/7 | 163 → 107 |
| GET pipeline | 255.6 | 115.1 | 110.0 | 2.32× | 5/7 | 147 → 142 |
| SET pipeline | 359.9 | 113.6 | 112.4 | 3.20× | 3/7 | 139 → 141 |

Each time is the median of block means or block p99s for an entire round
trip. Only 256 samples per large block contribute to each p99, so treat
tail differences as exploratory. Ratios use unrounded times. All four
beat Redis on mean latency in 7/7 large blocks. Individual GET and SET
results with independent clients are a [different workload](tcp-trials.md).

## Problem

TCP costs a round trip even with no key work. Larger batches expose the
per-key costs. MSET did a live lookup and then looked up the same name
again in store. Waiting for one random slot, row and page at a time
also serializes memory access. Pipelines already overlapped probes but
skipped the first eligible frame, leaving exactly 32 commands unbatched.

## Solution

1. Reuse the live row for ordinary undated MSET. Probe 32 evenly spaced
   key ranges at a time on large tables using the existing MGET lookup.
   Recheck a speculative miss after growth because an earlier pair may
   have inserted it. Keep writes in order. Irregular groups use scalar
   lookup. Expiries, notifications and MSETNX retain the original path.
2. Start eligible pipeline probes on the first frame. Keep full per-frame
   parsing, accounting and the normal fallback. Parse canonical two-digit
   lengths without a delimiter search. These changes were timed together,
   so the results cannot attribute small gains to individual edits.

## Notes

At 256 random keys native MSET took 38.0 µs vs 49.3 before and 66.4
on Redis. MGET took 37.2 vs 36.6 before and 51.1 on Redis. The small
read changes are inconclusive. An M2 Pro ARM64 LinuxKit run with three
blocks was noisy. At 1,024 keys MSET went from 1,106 to 493 µs vs 1,558
on Redis. MGET regressed from 347 to 510 µs vs 955 on Redis. Avoid a
general claim of faster reads. Both hosts are shared environments.

### Workload and verification

One TCP connection, one outstanding batch, TCP_NODELAY, RESP2, no shared
memory, TLS or persistence. Each fresh server starts with 262,144 keys.
Sample 12-byte keys uniformly with replacement from the full table or a
hot set of 256, overwrite with changing eight-byte values, warm up for
16 batches and measure 2,048 batches of 32 or 256 batches of 256/1,024.
Input generation is outside the timer. Within a block all servers get
the same ordered trace. A native client verifies every reply byte. After
each write case a second connection checks every distinct updated key.
CPU is Linux schedstat main-thread time per key including TCP work.

On ARM, check_bulk.py passed against Redis and the candidate under
RESP2 and RESP3, including growth, duplicate keys, binary values,
fragmented input and WATCH. Four of five selected Blood tests passed.
The random string comparison produced 37 discrepancies in 8,175 replies,
first at INCREX BYFLOAT saturation. Replaying seed 0 against c310307
reproduced the count and first mismatch. That issue remains open.

### How much room does TCP leave?

A [separate Xeon Platinum 8370C run](https://github.com/armancharan/bcache/actions/runs/53055474148)
compared Redis against a thread reading the same bytes and sending known
replies over loopback. There is no parsing, event loop, lookup or mutation
in replay. This is an optimistic reference, not an implementation or a
hard lower bound. Compare only within this host.

| 1,024 keys | Redis µs | Replay µs | 10× target µs | Time left per key over replay |
|---|---:|---:|---:|---:|
| MGET | 269.3 | 36.1 | 26.9 | Already over |
| MSET | 424.8 | 33.8 | 42.5 | 8.5 ns |
| GET pipeline | 522.6 | 38.3 | 52.3 | 13.6 ns |
| SET pipeline | 773.3 | 36.5 | 77.3 | 39.9 ns |

This subtraction assumes serial work. Overlap and placement could change
the budget. At 32 and 256 keys even replay missed 10× in all cases.
For large pipelines, measure parsing and per-command accounting separately
before changing the storage layout. Preserve individual replies and stats.

### Reproduce

[Raw block results](bulk.csv) identify each host and trial. Empty replay CPU
means unmeasured. Use Linux, Blood 0.0.19, Clang 19, Redis 8.12.2 and
Python 3.12+ with redis-server and redis-cli on PATH. On a clean disposable
checkout containing the driver and checks, build from the project root.
The client-only patch lets the common Python harness load on Linux.
Neither TCP server uses that client library.

```sh
export BLOOD_CC=clang-19 PYTHONPATH=bench/local
for pair in c310307:base b8d59e2:bcache; do
  dir=$(mktemp -d)
  git archive "${pair%:*}" | tar xf - -C "$dir"
  dest="$PWD/${pair#*:}"
  (cd "$dir" && blood check . && blood --frozen build --release bcache.main -o "$dest") || exit 1
done
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
clang-19 -O3 -Wall -Werror -shared -fPIC bench/linux/point.c -o point.so
python3 bench/linux/check_bulk.py
python3 bench/linux/bulk.py
BULK_FLOOR=1 python3 bench/linux/bulk.py
blood test -k 'plain GET and SET' -k 'MSET expires' -k 'string commands match Redis' -k 'changes since the last save'
```

Use BLOCKS=3 for the ARM server trial. Replay used seven blocks on x86 only.

See [pipelined SET trials](pipeline-set.md) for the follow-up with fixed CPU placement.
