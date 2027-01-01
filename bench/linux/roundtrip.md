# How fast is a cache that already knows the answer?

## Overview

On [one native Linux runner](https://github.com/armancharan/bcache/actions/runs/53146694562),
bcache finished a synchronous GET or SET sooner on average than Redis
in all 84 matched comparisons. A responder with the answer prepared in
advance beat bcache in all 84. These cover seven blocks, three CPU
placements, two sizes and two commands on a shared AMD EPYC 7763.

A single 128-byte GET illustrates how much room is left. With client
and server on separate physical cores the measured gap to replay was
4.61 µs in the median paired block. The range was 4.48 to 5.04 µs.
The server could match replay and still fall well short of twice
Redis throughput at one outstanding request.

```text
One GET over loopback TCP                   Lower is better
Redis 8.12.2     █████████████████████████████████████  36.83 µs
bcache           ██████████████████████████████████     33.81 µs
epoll replay     ██████████████████████████████▌        30.50 µs
blocking replay  █████████████████████████████          29.16 µs
2× Redis target  ──────────────────▍                    18.42 µs
```

Even the simpler replay took 86% of bcache's time in this case.
Matching it implies about 1.16× current throughput. The fastest
observed reference depends on where the processes run. On the same
logical CPU replay needed only 16.97 µs, but Redis also got faster.
Any speedup claim needs the same placement on both sides.

Median of seven block means in µs per exchange, lower is better.
Client and server used CPUs 0 and 2 for separate and both used CPU 0
for same. The client timer and memory comparison took about 31 ns.

| Placement | Request | Redis | bcache | epoll replay | Blocking replay |
|---|---|---:|---:|---:|---:|
| Default | GET 8 B | 38.79 | 35.23 | 32.10 | 31.64 |
| Default | SET 8 B | 42.22 | 36.59 | 33.06 | 32.13 |
| Default | GET 128 B | 40.32 | 36.81 | 33.27 | 31.06 |
| Default | SET 128 B | 40.26 | 36.65 | 33.01 | 31.36 |
| Separate | GET 8 B | 36.14 | 33.79 | 30.36 | 29.08 |
| Separate | SET 8 B | 38.11 | 33.66 | 30.34 | 28.90 |
| Separate | GET 128 B | 36.83 | 33.81 | 30.50 | 29.16 |
| Separate | SET 128 B | 38.01 | 33.77 | 30.40 | 29.12 |
| Same | GET 8 B | 21.47 | 20.17 | 18.03 | 16.89 |
| Same | SET 8 B | 22.41 | 20.53 | 18.43 | 17.07 |
| Same | GET 128 B | 21.95 | 20.32 | 18.13 | 16.97 |
| Same | SET 128 B | 22.62 | 20.42 | 18.13 | 16.91 |

### Does an application see the same difference?

Mixed hits, misses and expiring writes using hiredis. Entries show
bcache / Redis. Rates are thousands of commands/s, p99 is µs for a
complete batch, RSS is MiB. These are medians across seven blocks.
The native server used CPU 2 and the clients used CPUs 0 and 1.

| Linux | Connections | Batch | Rate | p99 | RSS |
|---|---:|---:|---:|---:|---:|
| EPYC | 4 | 1 | 84 / 84 | 81 / 84 | 36.2 / 44.6 |
| EPYC | 4 | 16 | 886 / 646 | 125 / 154 | 36.2 / 43.8 |
| EPYC | 32 | 1 | 91 / 88 | 665 / 647 | 36.3 / 45.0 |
| EPYC | 32 | 16 | 858 / 716 | 1102 / 1627 | 36.3 / 44.2 |
| ARM VM | 4 | 1 | 60 / 65 | 344 / 268 | 34.7 / 37.2 |
| ARM VM | 4 | 16 | 563 / 467 | 619 / 688 | 34.7 / 37.0 |
| ARM VM | 32 | 1 | 96 / 88 | 1464 / 2024 | 34.8 / 38.3 |
| ARM VM | 32 | 16 | 927 / 882 | 1466 / 2050 | 34.8 / 37.3 |

Across all 56 paired mixed trials, bcache used less RSS and PSS.
At depth 16 on EPYC it delivered 20–37% higher throughput with
lower batch p99. At depth one with 32 connections it lost on p99 in
all seven native blocks despite a 3% throughput lead. For four
connections the throughput difference was under 1% on EPYC.

The ARM VM had substantial variability. Blocking replay beat bcache
in only 63 of 84 single-request comparisons there. A control can lose
as scheduling changes between samples. These results establish a
practical reference for a particular exchange on a particular host.
They do not prove a universal lower bound on TCP latency.

## Problem

How much room is left to accelerate a synchronous GET or SET by
optimizing the cache itself? A 256-command pipeline spreads the
round trip across the whole batch. A client that needs the result
before issuing the next command pays for the entire round trip.

## Solution

Measure two real servers alongside two responders that already have
every reply in memory. All four receive the whole request and return
the same bytes through one persistent TCP connection with TCP_NODELAY.
The responders do no parsing, lookup, mutation, expiry or accounting.
One blocks in recv and the other waits in epoll first. The latter
adds a readiness wait on a single descriptor. A production event loop
does more work. A replay cannot serve a request it hasn't seen before.

Compare the default scheduler with the two ends pinned to separate
physical cores and to the same logical CPU. The last arrangement
serializes the client and server. It can speed a single exchange while
reducing capacity for other work. We did not change production affinity.

[Round-trip trials](roundtrip.csv) use 256 hot keys and either 8 or
128 random binary bytes per value. Each of seven randomized blocks
includes all four implementations, placements, sizes and both commands.
Requests and expected replies are built before timing. The client warms
up with 1,024 exchanges and measures the next 16,384, checking every
response. A second connection reads back every key on both real servers.
The timer control compares memory and reads the same clock without any
socket work. Its duration is reported separately and never subtracted.
Means use elapsed time divided by requests. Each p99 describes one trial.
Tables give medians across blocks. A difference in client time includes
scheduling jitter and interactions with socket processing. It cannot
isolate CPU spent looking up the key.

### Mixed workload

[Application trials](mixed.csv) use the hiredis library bundled with
Redis, ordinary TCP clients, 65,536 keys, 131,072 operations and the
same mix as [the earlier test](application.md). Each of four or 32
connections owns a disjoint key range. About 80% of commands are hits,
10% intentional misses and 10% SET EX 3600. A hot eighth of each range
receives about 80% of traffic. Values vary between 64 and 1,024 bytes.
The client generates and verifies data inside the timed loop. It also
reads back the full dataset after timing. The driver checks DBSIZE and
samples TTL. Each server uses the same seed, CPU placement and depth
within a block. Seven blocks shuffle server and workload order.

The mixed workload records whole-batch latency including client work
and server process CPU between the first and last worker samples. RSS
and PSS are total process measurements after readback and worker exit.
Each connection waits for its own batch, so a faster server also takes
more requests per second. A comparison at identical offered load would
answer a different question about tail latency.

## Notes

Both tests run over Linux loopback with persistence disabled and a
fresh server for each sample. The shared native runner and ARM64 VM
do not establish production network latency or independent customer
results. The ARM64 host had other work running during measurement.
Its samples are retained to show variation under contention.

### Reproduction

Use a disposable checkout with Blood 0.0.19 and REDIS_SRC pointing
to the built Redis 8.12.2 source tree including hiredis.

```sh
set -eu
export PATH="$REDIS_SRC/src:$PATH" CC=clang-19 BLOOD_CC=clang-19
export BIN=./bcache PYTHONPATH=bench/local
blood check .
blood --frozen build --release bcache.main -o bcache
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
clang-19 -O3 -Wall -Wextra -Werror -shared -fPIC bench/linux/point.c bench/linux/roundtrip.c -o roundtrip.so
BLOCKS=7 python3 bench/linux/roundtrip.py
HI="$REDIS_SRC/deps/hiredis"
for n in 4 32; do
  clang-19 -O3 -DLANES=$n -Wall -Wextra -Werror -pthread -I"$HI" bench/linux/cache_client.c "$HI/libhiredis.a" -o cache-$n
done
BLOCKS=7 python3 bench/linux/mixed.py
```
