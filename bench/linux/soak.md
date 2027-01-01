# Can 32 individual clients keep going for half an hour?

## Overview

Both servers completed all six half-hour runs between them on ARM64
Linux. The client checked 654,311,424 timed replies and read every
key back. At a target of 60,000 commands/s, bcache used less server
CPU in each pair but more resident memory and had higher p99 from
actual start. A shorter x86-64 check reversed the latter two results.

## Problem

A short test can miss a long queue. A client that waits for the previous
reply can be late starting its next request. Timing only the request it
eventually sends omits that wait. Measuring from the schedule alone
can make a slow client or a stalled VM look like a slow server.

## Solution

Use 32 persistent hiredis connections over Linux loopback TCP. Each
connection issues one command at a time, with one randomized arrival per
period. Late requests retain their intended start times. No pipelining
during measurement. The driver checks every reply, including binary
contents and versions. Setup and final readback use batches of 16.
Each connection owns a separate range of the 65,536 keys. Roughly 80%
of commands are GET hits, 10% GET misses and 10% SET EX 3600 replacements
with values of 64, 128, 256 or 1,024 bytes. Persistence is off.

Use private client histograms in windows of 4,194,304 operations.
Connections, key versions and schedules continue through window boundaries.
Merge counts before computing percentiles for the whole run. The
[client patch](soak.patch) uses about 19 MiB of histogram space for
26 windows. It changes only the benchmark. Each latency column below
is a separate p99, in milliseconds.

* **Lag** measures scheduled time to actual start, including any wait
  on earlier commands.
* **Request** measures actual client start through reply validation.
  That includes client CPU, kernel time, scheduling and server work.
* **Total** measures scheduled time through validation. Percentiles
  cannot be added to decompose a particular request.

### ARM64 Linux VM

26 windows per run, 109,051,904 timed requests over 30 minutes 18 seconds
each. Redis 8.12.2 with libc. One CPU for each server in turn, four
for the clients. A separate low-duty restart check ran in the same VM
during the first 70 minutes, including periodic writes and restarts.
This is a shared environment. [Raw measurements](soak-arm64.txt).

| Pair | Server | Lag | Request | Total | Request p99.9 | One CPU | RSS MiB |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Redis | 13.3 | 0.770 | 13.8 | 3.2 | 70.55% | 37.72 |
| 1 | bcache | 12.4 | 0.778 | 13.0 | 3.1 | 67.28% | 38.43 |
| 2 | bcache | 20.5 | 1.0 | 21.1 | 4.1 | 66.82% | 40.41 |
| 2 | Redis | 7.8 | 0.573 | 8.2 | 2.6 | 70.12% | 37.63 |
| 3 | Redis | 10.1 | 0.684 | 10.6 | 2.6 | 70.03% | 37.67 |
| 3 | bcache | 31.4 | 1.4 | 31.9 | 4.5 | 66.63% | 38.46 |

### x86-64 Linux cross-check

Three windows per run, 12,582,912 timed requests over 3 minutes 30 seconds
each. Shared EPYC 9V45, Redis 8.12.2 default Linux build, one CPU
per server and two client CPUs. Same first three windows of offered
traffic per seed. [Raw measurements](soak-x86.txt) ·
[Native run](https://github.com/armancharan/bcache/actions/runs/53194813116).

| Pair | Server | Lag | Request | Total | Request p99.9 | One CPU | RSS MiB |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Redis | 0.735 | 0.284 | 1.2 | 1.0 | 63.62% | 43.96 |
| 1 | bcache | 0.769 | 0.274 | 1.2 | 1.0 | 59.41% | 39.77 |
| 2 | bcache | 0.118 | 0.123 | 0.233 | 0.923 | 57.66% | 39.86 |
| 2 | Redis | 0.130 | 0.161 | 0.280 | 0.904 | 64.09% | 43.99 |
| 3 | Redis | 0.966 | 0.290 | 1.4 | 1.0 | 63.89% | 44.02 |
| 3 | bcache | 0.694 | 0.272 | 1.1 | 1.0 | 59.20% | 39.77 |

## Notes

All runs met the offered rate over the full interval. This does not
establish a maximum sustainable rate. Sequential runs can experience
different host load. Three pairs on each system cannot separate the
effects of architecture, duration, allocator, placement and host
scheduling. Lower CPU did not guarantee a shorter tail.

RSS is the median of samples at approximately 30-second intervals.
CPU is process CPU time divided by elapsed time. Each sample line
contains a window number (−1 for the whole run), operation count and
three groups for lag, request and total. Each group contains p50, p99,
p99.9, maximum in ns, count at least 1 ms and count at least 101 ms.
Percentiles report the lower bin edge, with 1 µs bins below 1 ms
and 100 µs bins thereafter. UINT64_MAX denotes a percentile in the
overflow bin. Maxima and slow counts use the original observations.

### Reproduction

Use a disposable checkout at 41bd1be, Blood 0.0.19, Clang 19 and
[Linux setup](inprocess.md#reproduce) through client.dylib. Use the
Redis 8.12.2 source tree for hiredis. Set WINDOWS=3 for the shorter test.
The server sources match b296d16. The ARM client was built separately
from the same patched C file.

```sh
set -eu
export BIN=./bcache PYTHONPATH=bench/local WINDOWS=26 BLOCKS=3 RATE=60000
HI="$REDIS_SRC/deps/hiredis"
git apply bench/linux/soak.patch
clang-19 -O3 -DWINDOWS=$WINDOWS -Wall -Wextra -Werror -pthread -I"$HI" bench/linux/cache_client.c "$HI/libhiredis.a" -o soak
python3 bench/linux/soak.py > samples.txt
python3 bench/linux/soak_report.py samples.txt
```
