# Expiring SETs at pipeline depth 256

## Overview

The earlier 12.3% regression did not reproduce. On a fresh EPYC 7763,
current was within 0.2% of the older build. Checking deadlines ahead of
writes gained 4.9% over current and lowered batch p99 by 13.7%. On Xeon
the gain was 3.1%. The change won 17 of 18 paired x86 throughput blocks.
The ARM VM showed no reliable benefit.

| CPU | Build | M SET/s | Batch p99 µs | Main CPU ns/SET | RSS MiB |
|---|---|---:|---:|---:|---:|
| EPYC 7763 | Before compatibility | 2.769 | 126.6 | 270 | 19.43 |
| | Current | 2.764 | 129.2 | 267 | 19.45 |
| | Gather | 2.899 | 111.5 | 254 | 19.44 |
| | Redis | 0.823 | 362.1 | 1116 | 24.79 |
| Xeon 8573C | Before compatibility | 3.171 | 104.4 | 222 | 19.66 |
| | Current | 3.214 | 105.5 | 219 | 19.49 |
| | Gather | 3.314 | 97.5 | 207 | 19.58 |
| | Redis | 0.951 | 317.7 | 957 | 24.59 |

The [18-case EPYC controls](renewal-controls.csv) repeated the target
gain in four of five blocks (2.692 → 2.894 M/s, 127 → 114 µs, RSS
+224 KiB). Across cases, median throughput relative to current was
1.001× and RSS 1.006×. Against Redis the medians were 1.180× and 0.822×.
The 8-byte plain SET control at depth 256 lost 4.0% with p99 rising
from 97 to 109 µs. [50-client plain SET](renewal-50.csv) at that depth
lost 2.0% with p99 up 4.2%. Retest those on dedicated hardware before
generalizing. In controls, prior/base means current and compat/candidate
means gather.

Forced inlining trailed current on Xeon. Shorter expiry groups improved
depth 16 by 24% on EPYC but only beat the older build in four of nine
depth-256 blocks. Keep that experiment separate.

On ARM64 Linux in a VM the candidate fell from 2.223 to 2.166 M/s
relative to current and p99 rose from 359 to 751 µs. A repeat with
the same binary under two names (current and sham) yielded 2.789 and
2.727 M/s versus 2.770 for gather. Batch p99 was 140 and 139 µs versus
146 µs. The repeat reduces confidence in the size of the loss. ARM tail
latency remains a risk.

## Problem

The [prior EPYC 7763 run](compatibility.md) measured 2.883 → 2.529
million SETs/s in five paired blocks. Recovering a 12.3% drop takes a
14.0% increase from the lower rate. Neither the renewal loop nor the
date table changed between those builds. The original host is a shared
runner. A different CPU or different job cannot establish the cause.

## Solution

Keep the parser, byte comparisons, 32-row limit and ordinary fallback.
Once key probes finish, check the independent expiry cells before the
first store. A missing, persistent or expired row ends the eligible prefix
when reached. An accepted write can only replace a live date with another
live date at the batch clock. This preserves the validity of later probes.
Read the old date again in commit order so repeated rows contribute the
correct change to the deadline sum. The first accepted write schedules
the common deadline. No new persistent fields, buffers or polling.

## Notes

The [discovery job](https://github.com/armancharan/bcache/actions/runs/53109637083)
tested the two baselines, in-place renewal alone (compact), compact with
early deadline checks (gather), and compact with forced inlining (inline).
The [second job](https://github.com/armancharan/bcache/actions/runs/53110529013)
also tested groups of 8–32 complete expiry frames (short) on the current
baseline. An earlier job stopped while building Redis and produced no samples.

[Raw samples](renewal-cost.csv) use nine shuffled blocks per comparison.
Each uses fresh processes, separate CPU affinity for server and generator,
persistence disabled, 65,536 seeded keys, 128-byte binary values and EX 3600.
One timed loopback TCP connection issues 256 batches of 256 random SETs.
The other five cases run in seeded order too. The client checks every
response, reads all final values from a peer and samples 16 TTLs.
Rates, batch p99, main-thread scheduled CPU per command and post-case
process RSS are separate medians. CPU excludes helper threads and is
measured around the timed trace with Linux schedstat. RSS includes code
and allocator overhead. Paired wins compare throughput within each block.

[Expiry checks](check_renew.py) cover changed options, invalid deadlines,
WATCH, fragmented requests, repeated rows, persistent keys, SLOWLOG and
actual expiry. On ARM, disabling the deadline sum update in a disposable
build failed the mean TTL check. Disabling background expiry in a separate
test verified a lazy expiration and a missing key in a single group.
The latter test was added after launching the native jobs. The ARM candidate
passed 19 focused Blood tests and the TCP, restart, socket mode, decimal
and half-close checks. This is targeted validation.

### Reproduce

Use the [Linux build and client setup](locality.md#notes) with Blood
0.0.19, clang-19 and Redis 8.12.2. Build b8e9384 as base, a97c4e6 as
current and 03f4311 as bcache. For the exact draw order also supply the
short binary from the second job. The additional controls compare current
against bcache and Redis.

```sh
export PYTHONPATH=bench/local BIN=./bcache
python3 bench/linux/check_renew.py
BLOCKS=9 python3 bench/linux/renewal_cost.py base current bcache
python3 bench/linux/renewal_report.py bench/linux/renewal-cost.csv
# In a separate controls directory with current named base
CACHE_TRIAL=compat BLOCKS=5 python3 bench/linux/cache_mix.py
BLOCKS=5 python3 bench/linux/client50.py
```

The first job used 6e9c505 for compact. Its gather and inline patches
are in [the trial commit](https://github.com/armancharan/bcache/commit/6d52cd5387b6ab26203c5bc96adfb8c7c1b4f830).
The [confirmation commit](https://github.com/armancharan/bcache/commit/2a208ca02fc1a7b6a67a743a574ae5c9cab038f2)
includes the short patch against current. The focused CSV calls the
bcache executable gather and labels the historical build base.

[Follow-up on 8–31 buffered expiry frames and plain SET controls](expiry-spans.md).
