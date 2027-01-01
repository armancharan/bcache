# Mixed cache traffic with hiredis

## Overview

The selected bcache server (3615270) served more commands and used
less resident memory than Redis 8.12.2 in all four comparisons by median.
The lead was 3–4% for individual requests and 11–31% for batches of 16.
At depth one ARM bcache p99 was 44% higher than Redis despite a lower
median latency. These results do not support a general 2× claim.

## Problem

Uniform overwrites with deep pipelines hide the costs of variable-size
allocation, misses and synchronous requests. A client that must wait for
each result also cares about slow responses. The previous
[Linux milestone](milestone.md) measures those costs separately.

## Solution

Use 32 concurrent connections via the hiredis library bundled with Redis
8.12.2. Each worker owns 2,048 keys so that the expected value of every
read is deterministic even under concurrent writes. Each issues 4,096
commands after preload. About 80% are hits, 10% intentional misses and
10% writes. About 80% target the hottest eighth of each range. A write
refreshes the one-hour expiry and cycles through 64, 128, 256 and 1,024
bytes. Verify every reply during timing, then re-read all 65,536 keys,
check database size and sample expiry. Count from first worker start
through last completion, including generation, hiredis formatting,
parsing and client validation. RSS is total resident server memory
measured after readback and worker disconnection.

[Native Xeon 8573C](https://github.com/armancharan/bcache/actions/runs/53070281174)
and [all paired samples](application.csv). Five randomized blocks.
Median thousands of commands/s, median within-block p50 and p99 in µs
for a complete batch, RSS in MiB. Entries show bcache / Redis.

| Linux | Depth | k/s | p50 | p99 | RSS |
|---|---:|---:|---:|---:|---:|
| Xeon | 1 | 127.3 / 122.4 | 235 / 241 | 482 / 492 | 36.8 / 44.7 |
| Xeon | 16 | 1125.9 / 862.4 | 361 / 560 | 931 / 954 | 36.8 / 44.2 |
| ARM VM | 1 | 119.8 / 116.3 | 241 / 258 | 573 / 398 | 35.3 / 37.8 |
| ARM VM | 16 | 1251.6 / 1131.5 | 369 / 405 | 811 / 893 | 35.3 / 37.4 |

## Notes

The [eight-reply trial](eight.patch) flushes the first seven responses
when the eighth arrives, using existing backpressure and partial-write
handling. On x86 at depth one it lost all five blocks on both throughput
and p99 versus bcache. ARM p99 improved from 573 to 550 µs but remained
well above Redis. The server keeps its original scheduling.

Single-host loopback, no persistence, no TLS. Server CPU 2 and client
CPUs 0–1 on Xeon, server CPU 1 and client CPUs 0, 2, 3, 4 on ARM.
Client CPU and scheduling matter. These tests cover overwrites, size
changes and repeated TTL renewal. They do not exercise concurrent writes
to the same keys, remote networks, eviction or sustained expiry churn.

Use an isolated checkout of 757e713 and the [Linux toolchain](locality.md#notes)
with REDIS_SRC pointing to the built Redis 8.12.2 source tree.

```sh
set -e
export BLOOD_CC=clang-19 PYTHONPATH=bench/local
export PATH="$REDIS_SRC/src:$PATH"
blood check .
blood --frozen build --release bcache.main -o base
git apply bench/linux/eight.patch
blood check .
blood --frozen build --release bcache.main -o bcache
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
HI="$REDIS_SRC/deps/hiredis"
clang-19 -Wall -Werror -O3 -pthread -I"$HI" bench/linux/cache_client.c "$HI/libhiredis.a" -o cache-client
python3 bench/linux/check_ready.py
python3 bench/linux/check_overlap.py
BLOCKS=5 python3 bench/linux/application.py
```
