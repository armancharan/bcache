# Execution cost of a pipelined SET on Linux

## Overview

Keep the #61 server. On the Xeon 6975P-C repeat, 10× Redis requires
21.90 million plain SETs/s or 45.7 ns/SET on one core. The existing
server used 124.8 ns, leaving a 79.1 ns gap. Restricting writes to
1,024 hot keys brought that down to 99.8 ns. Neither write-loop change
closed the gap while preserving expiry performance.

Real server medians, 65,536 active keys, 128-byte values, seven blocks
on the Xeon repeat. Rates are million SETs/s. RSS is total MiB.

| Build | Plain | Batch p99 ms | RSS | EX 3600 | Batch p99 ms | RSS |
|---|---:|---:|---:|---:|---:|---:|
| #61 | 8.006 | 2.048 | 18.93 | 7.178 | 2.150 | 19.54 |
| Deferred accounting | 7.847 | 2.107 | 18.84 | 7.095 | 2.258 | 19.52 |
| Fixed copy | 7.940 | 2.078 | 18.91 | 7.048 | 2.223 | 19.60 |
| Redis | 2.190 | 7.696 | 24.50 | 1.605 | 10.166 | 26.98 |

The real lead was 3.66× plain and 4.47× with expiry. The 8-byte
plain case reached 9.357 million/s versus 2.522 on Redis. The 50-client
test uses deep pipelines and warm overwrites. It says little about
individual requests or key creation.

### How much room is left?

Diagnostic peer, same Xeon, plain 128-byte requests. Each row adds work.
Costs are median thread CPU ns per command. The two threads can overlap.

| Work | Peer | Client |
|---|---:|---:|
| Transfer, fixed batch size | 34.9 | 36.5 |
| Check fixed framing | 34.8 | 35.2 |
| Copy values to known destinations | 42.4 | 42.3 |
| Read the clock after each copy | 64.7 | 63.1 |

The framing difference is within noise. Adding clocks coincided with
22.3 ns more peer CPU, including possible effects on memory overlap.
Even granting free key lookup and expiry, that last simplified loop
misses the target. Removing one timer alone would also leave most of
the real server gap. The real client's 46.5 ns per SET is close to the
target too. A faster server would need a client scaling check.

### What changed across hosts?

On AMD EPYC 7763 the baseline ran at 6.285 million/s plain and
5.866 million/s with expiry, versus 1.434 and 1.016 for Redis.
Deferred accounting improved the median paired plain rate by 4.2%
and won eight of nine blocks. It lost six of nine with expiry.
On the Xeon it lost six of seven in both cases. On the ARM64 VM it
won four of five plain and two of five with expiry. The combined
variant lost five of nine EPYC expiry pairs and three of five on ARM.
These comparisons use the full key range and 128-byte values.

Instrumented EPYC elapsed ns per SET, medians for full groups only.
The hot case uses 1,024 active keys. Coverage was 99.95% for the
full range and 95.92% for hot keys. The final row is a separate test.

| Stage | Plain | EX 3600 | Hot plain |
|---|---:|---:|---:|
| Hash | 12.4 | 12.7 | 12.4 |
| Initial slot | 2.2 | 2.3 | 1.3 |
| Collision scan | 5.9 | 5.9 | 2.0 |
| Row header | 4.9 | 5.2 | 2.2 |
| Key check | 14.5 | 15.5 | 6.0 |
| Transition to overwrite | 1.0 | 2.4 | 1.0 |
| Overwrite and accounting | 70.0 | 78.5 | 56.0 |
| Clock loop control | 28.8 | 28.8 | 28.8 |

The largest measured interval still combines scattered writes with
command timing. A [separate replay](https://github.com/armancharan/bcache/actions/runs/53138026294)
on a Xeon 6975P-C kept the clock count fixed and moved each set of
32 reads after its 32 copies (mode 4). With full-range 128-byte plain
frames, median peer CPU was 42.23 ns without clocks, 65.35 interleaved
and 64.86 grouped. Grouped cost less in seven of nine blocks, but the
difference of medians was only 0.49 ns. On hot keys that difference
was 4.57 ns. Grouped readings lose individual completion times and
cannot replace real command timing. See [samples](execution-clocks.csv)
and [source](https://github.com/armancharan/bcache/tree/cedb681bc4ec401f2639a69fd1b120ed84ff922c).
Run `CLOCK_GROUPS=1 BLOCKS=9 python3 bench/linux/floor.py` with the
environment below to select modes 2, 3 and 4.

## Problem

At 10× Redis, the wall budget in ns per SET equals 100 divided by
Redis throughput in millions/s. A single saturated server core must
fit inside that budget. The [previous measurement](working.md) left a
gap of about 78 ns for random 128-byte overwrites. That gap depends
on the host. CPU time from different threads can overlap.

## Solution

Use three different measurements. Only uninstrumented servers running
real SET count for the Redis comparison.

1. [Real SETs](execution-working.csv). Compare #61 (`c8b1cc7`) with
   two changes to `overwrite_run`. **Fixed** exposes a constant copy
   length to the compiler when the value is 128 bytes. **Deferlog**
   keeps each end timestamp, stores 32 elapsed times in 256 bytes of
   temporary space, then records samples in command order after the
   successful prefix. That shifts where accounting time lands in the
   reported durations. **Both** combines them. The Redis reference is
   8.12.2. The profile rows are diagnostic only.
2. [Group timings](execution-stages.csv). The profile build splits
   hashing from slot reads and timestamps boundaries around full groups
   of 32. The overwrite interval includes frame and storage validation,
   expiry updates where applicable, copies, per-command clocks,
   accounting and reply construction. The transition interval includes
   the date checks for renewals. A separate loop of 32 clock reads
   follows each full group. Divide stage totals by covered commands.
   These are elapsed times inside instrumented code. Splitting the
   loop changes memory overlap. The clock control is separate and
   cannot be subtracted to recover an exact uninstrumented cost.
3. [Replay controls](execution-floor.csv). A second thread handles the
   same 50 TCP sockets and returns the expected OK bytes. Mode 0 only
   transfers batches. Mode 1 checks every byte outside the key and
   value against a known frame template. Mode 2 also copies each value
   into a flat array using row numbers supplied by the trace generator.
   Mode 3 adds a monotonic clock read after each copy. The driver checks
   the entire final array in modes 2 and 3. None parses arbitrary RESP,
   looks up keys, manages expiry, updates statistics or supports other
   clients. EX changes wire size only. These are achievable costs for
   one simplified implementation, not a mathematical lower bound.
   Replay uses poll and a different buffer layout and scheduling policy
   from bcache. Its times and the group profile are not additive.

## Notes

All real servers use the [fixed quota](service.md) with persistence off,
loopback TCP, 50 clients, one batch of 256 outstanding per client and
1,638,400 SETs per sample. Preload 65,536 keys and generate random
binary values before timing. Each block shuffles server order. Each
client has disjoint keys. Check every reply, SET count, database size,
final values and sampled TTLs. Each process starts fresh. Server CPU
covers the main thread, client CPU covers the driving thread and RSS
covers the server process. Batch p99 ends at the last reply. Replay
runs separately from real SETs with the same traces and core placement.

- [First native run](https://github.com/armancharan/bcache/actions/runs/53136300414)
  and [sources](https://github.com/armancharan/bcache/tree/2aaf4bb11c9013d66c796a8f2a1532e36c7ed7a6).
  Nine blocks for the full range, five for 1,024 active keys.
- [Native repeat](https://github.com/armancharan/bcache/actions/runs/53136478782)
  and [sources](https://github.com/armancharan/bcache/tree/afccb1ef70c3ea57ff136c5a338ee1fbeb0ba519).
  Seven blocks per case, including replay. The repeat excludes both
  and profile. The shared Ubuntu runners used Blood 0.0.19 and Clang 19.
- ARM64 Linux VM with libc Redis, five blocks per case. The first
  native run and VM also include five blocks of the [single-client
  controls](execution-cache.csv). Interpret VM timings separately.

The source trees include each experiment patch and build commands
in `.github/workflows/service.yml`. To repeat the full-range comparison,
build the service and local helpers as in the repeat workflow. Place
the unmodified release binary at `./base` and redis-server on PATH.

```sh
export PYTHONPATH=bench/local WORKING=65536 VALUE_BYTES=128 BLOCKS=7
python3 bench/linux/floor.py
python3 bench/linux/service.py base
```
