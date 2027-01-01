# Does the tail advantage last?

## Overview

**Only part of it did.** On [another EPYC 9V74 runner](https://github.com/armancharan/bcache/actions/runs/53151401585),
bcache had the lower scheduled p99 in 13 of 14 paired runs. At
80,000 commands/s the ratio of median scheduled p99s was 1.41×.
After the client actually started a request, p99 differed by 2%.

```text
32 synchronous clients · 80,000 commands/s · lower is better

                              Redis       bcache
Scheduled p50                  229 µs       215 µs
Scheduled p99                1,713 µs     1,213 µs
Scheduled p99.9              6,098 µs     4,983 µs
Actual start to reply p99      446 µs       438 µs
Resident memory               44.1 MiB     39.8 MiB
```

## Problem

The [short runs](paced.md) captured just 1.64 seconds of scheduled
traffic at 80,000/s. They showed a 4.51× gap with jitter and all
server threads pinned. A real connection pool stays open and keeps
updating the same keys. Do the first seconds resemble the rest?

## Solution

Keep each connection, dataset, request generator and schedule running
for 16 consecutive windows of 131,072 commands. Measure over the full
run, then compute each window separately after the clients finish.
Late requests belong to the window when they were due.

| Rate | Server | First window p99 | Later windows p99 | Full run p99 | Full run service p99 | RSS |
|---:|---|---:|---:|---:|---:|---:|
| 60,000/s | Redis | 1,121 µs | 320 µs | 349 µs | 232 µs | 44.2 MiB |
| 60,000/s | bcache | 319 µs | 313 µs | 320 µs | 200 µs | 39.7 MiB |
| 80,000/s | Redis | 2,641 µs | 1,206 µs | 1,713 µs | 446 µs | 44.1 MiB |
| 80,000/s | bcache | 733 µs | 911 µs | 1,213 µs | 438 µs | 39.8 MiB |

First and later columns summarize scheduled p99 over seven first
windows and 105 later windows respectively. Full-run columns report
the median of seven whole-run percentiles. All use microseconds.
The full-run numbers include the first window and all outliers.

At 60,000/s the first window accounts for most of the separation.
At 80,000/s Redis improved and bcache got slower after the first
window. The worst whole-run scheduled p99s were 67.67 ms for Redis
and 12.57 ms for bcache. The worst blocks occurred at different
times. The measurements show sensitivity to scheduling and load.
They do not attribute stalls to a particular server subsystem.

## Notes

[28 runs](steady.csv) · [448 windows](windows.csv). Same hiredis mix,
loopback TCP, no persistence, one outstanding command per connection,
32 connections, seven shuffled blocks, fresh client seeds 501–507.
Jitter and full server CPU pinning are on. CPU 2 serves and CPUs 0–1
drive the clients. bcache 30f6511 and Redis 8.12.2 complete the full
trace including all late starts. The slowest run at 80,000/s averaged
79,934/s. Every reply and final value is checked. This is a shared
runner. The first and later windows share a process, so they are
correlated. The earlier run used a different runner and revision.

Reproduce after the [Linux build steps](roundtrip.md#reproduction)
including client.dylib. Compile and run with the same window count.

```sh
export WINDOWS=16 BLOCKS=7 RATES="60000 80000" SEED=500
HI="$REDIS_SRC/deps/hiredis"
clang-19 -O3 -DLANES=32 -DWINDOWS=$WINDOWS -Wall -Wextra -Werror -pthread -I"$HI" bench/linux/cache_client.c "$HI/libhiredis.a" -o cache-32
export PACED_ONLY=1 JITTER=1 PIN_ALL=1
python3 bench/linux/mixed.py
```
