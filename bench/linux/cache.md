# Linux cache milestone

## Overview

At b419ec5 bcache had higher median throughput and lower median server
resident memory than Redis 8.12.2 in **18 of 18** cases on the
[AMD EPYC 9V74 runner](https://github.com/armancharan/bcache/actions/runs/53067688135)
and **17 of 18** on an M2 Pro ARM64 Linux VM. Only two workloads cleared
2× on both. Neither host reached 10×. This is a loopback baseline.
Single-request differences of a few percent are too close to rely on.

For a more conservative reading, require a 5% throughput lead, lower RSS,
both wins together in at least four of five blocks and no regression in
median batch p99. **11 of 18** workloads meet that check on both machines.
This is a descriptive filter chosen after the runs, without a statistical
significance claim. The scenarios share processes and are correlated.

## Problem

Deep pipelines hide round trips. Many applications use short pipelines,
store larger values and set expiry. A useful comparison needs to check
both speed and the memory required to serve the same data.

## Solution

Speed is bcache throughput divided by Redis throughput. RSS is bcache
resident memory as a share of Redis RSS. Each uses the ratio of medians.
Wins count paired blocks with higher throughput and lower RSS together.
EX means keys start with a one-hour expiry and each write refreshes it.
Mixed means seven GETs followed by one SET, twice per batch.

| Bytes | EX | Command | Depth | x86 speed | RSS | Wins | ARM speed | RSS | Wins |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 8 | no | GET | 1 | 1.049× | 85.3% | 5/5 | 1.016× | 86.5% | 3/5 |
| 8 | no | GET | 16 | 1.100× | 85.2% | 5/5 | 1.035× | 86.5% | 4/5 |
| 8 | no | MIXED | 16 | 1.120× | 85.2% | 5/5 | 1.121× | 86.5% | 4/5 |
| 8 | no | SET | 1 | 1.057× | 85.3% | 5/5 | 1.010× | 86.6% | 4/5 |
| 8 | no | SET | 16 | 1.133× | 85.2% | 5/5 | 1.137× | 86.5% | 5/5 |
| 8 | no | SET | 256 | 2.503× | 85.2% | 5/5 | 2.399× | 86.5% | 5/5 |
| 128 | no | GET | 1 | 1.051× | 83.2% | 4/5 | 0.989× | 88.8% | 2/5 |
| 128 | no | GET | 16 | 1.135× | 83.2% | 5/5 | 1.098× | 89.0% | 5/5 |
| 128 | no | MIXED | 16 | 1.103× | 83.2% | 5/5 | 1.084× | 88.9% | 5/5 |
| 128 | no | SET | 1 | 1.066× | 83.2% | 5/5 | 1.005× | 89.0% | 4/5 |
| 128 | no | SET | 16 | 1.134× | 83.2% | 5/5 | 1.102× | 88.8% | 4/5 |
| 128 | no | SET | 256 | 2.423× | 83.2% | 5/5 | 2.479× | 88.8% | 5/5 |
| 128 | yes | GET | 1 | 1.061× | 80.2% | 5/5 | 1.042× | 84.7% | 4/5 |
| 128 | yes | GET | 16 | 1.148× | 81.2% | 5/5 | 1.062× | 84.7% | 4/5 |
| 128 | yes | MIXED | 16 | 1.091× | 79.4% | 5/5 | 1.111× | 84.7% | 4/5 |
| 128 | yes | SET | 1 | 1.070× | 81.0% | 5/5 | 1.032× | 84.8% | 4/5 |
| 128 | yes | SET | 16 | 1.113× | 79.3% | 5/5 | 1.118× | 84.7% | 5/5 |
| 128 | yes | SET | 256 | 1.525× | 80.1% | 5/5 | 1.615× | 84.6% | 5/5 |

## Notes

[Raw samples](cache.csv) · [Client](cache_mix.py) · [Build and reproduce](locality.md#notes)

Five randomized blocks per platform. A fresh server per mode, value size
and expiry policy starts with 65,536 distinct 12-byte keys. Uniform random
hits and overwrites use changing binary payloads. Six cases per process
run in shuffled order, identical for each server within a block. A single
TCP client waits after each batch, with 8,192 commands at depth 1 and
65,536 otherwise. All replies are checked inside timing, then another
connection verifies the full final dataset and samples expiry. The test
does not wait for the deadlines to elapse. Total RSS comes from Linux
smaps_rollup immediately after each case. It includes libraries, allocator
retention and prior cases. It is neither peak RSS nor bytes allocated per
key. Redis was built from source on x86 and used libc on ARM. Compare
within platforms. Snapshots and AOF were off, with no TLS.

The keys build is the selected change. Base is the prior build. Depths
below 32 cannot activate the new probe on these isolated batches.
Most of this lead predates the lookup change. Batch p99 includes the
round trip, with just 256 batches at depth 256. Client and server used
CPUs 0 and 2 on x86, 0 and 1 on ARM.

Before generalizing to a deployed service, repeat on independent hosts
with an ordinary Redis client, bounded offered load, concurrent connections,
cache misses, eviction and TTL churn. Compare sustained throughput at
the same latency budget and verify recovery with the intended persistence
policy. The [known compatibility limits](../../LIMITS.md) still apply.
