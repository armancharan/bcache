# A million sessions under a memory limit

## Overview

On ARM64 Linux, bcache completed three trials with 1,048,576 live
sessions under a 256 MiB container limit. Linux terminated each of the
three Redis processes at that limit. Both servers completed the same
work at 320 MiB and with 786,432 sessions at 256 MiB. This is a specific
capacity test with eviction disabled. Reserve headroom for actual
traffic, persistence, replication and recovery.

## Problem

Many applications read and refresh a session together. Replacement
must preserve the old value in the reply. Rotating an identifier
retires one key and creates another. A cache that drops a session
to fit the budget fails this workload.

## Solution

Eight hiredis clients own disjoint key ranges. They load 128-byte
binary values under 25-byte keys with 30-minute deadlines. About 70%
of operations use GETEX EX 3600 to refresh, 10% look up a missing
generation, 10% use SET XX EX 3600 GET, and 10% send DEL followed by SET
NX EX 3600 in one batch. Rotation counts as one operation with two
commands and offers no atomicity across clients. About 80% of accesses
target one eighth of each client's range.

Each timed run consists of 262,144 operations. The client checks all
replies and reads back every value and PTTL after timing. Untouched
sessions must retain the shorter lifetime. The unrestricted driver
also checks DBSIZE, evictions and expirations. Both servers use Linux
loopback TCP, RESP2, one server CPU, and no persistence. These synthetic
runs model turnover, without waiting for natural expiry.

## Notes

[EPYC 9V74](https://github.com/armancharan/bcache/actions/runs/53205586613)
used the default Redis 8.12.2 Linux build. The ARM64 VM used Redis
8.12.2 built with libc. Each cell shows median **bcache / Redis** from
unrestricted runs. Depth counts operations per batch. p99 covers the
entire batch. RSS is the server footprint after readback. The CSVs
also give Linux VmHWM, an approximate high-water mark that uses
different accounting from smaps_rollup.

| Host | Sessions | Depth | Thousands/s | p99 µs | RSS MiB |
|---|---:|---:|---:|---:|---:|
| EPYC | 65,536 | 1 | 105 / 101 | 130 / 112 | 21 / 26 |
| EPYC | 65,536 | 16 | 896 / 686 | 249 / 312 | 21 / 26 |
| EPYC | 786,432 | 1 | 103 / 99 | 132 / 115 | 162 / 196 |
| EPYC | 786,432 | 16 | 704 / 588 | 311 / 376 | 162 / 196 |
| EPYC | 1,048,576 | 1 | 103 / 90 | 131 / 131 | 214 / 279 |
| EPYC | 1,048,576 | 16 | 693 / 420 | 311 / 712 | 214 / 279 |
| ARM VM | 1,048,576 | 1 | 102 / 95 | 140 / 133 | 212 / 277 |
| ARM VM | 1,048,576 | 16 | 790 / 465 | 272 / 774 | 212 / 277 |

Redis won individual p99 in 23 of 27 EPYC pairs. bcache won p99 in
all 27 batched pairs. Compare the different sizes before extrapolating.
[108 EPYC samples](session-x86.csv) · [60 ARM samples](session-arm.csv).

The [separate container test](session-cap.txt) uses depth 16 only.
The client shares the server's loopback and PID namespaces but has a
separate memory budget. Swap is disabled. On completed runs the log
gives cgroup memory.peak in bytes, elapsed time, p50, p99 and process
CPU time in ns. An oom record requires Docker's OOMKilled and exit 137.
The server had no application-level memory ceiling. A production
operator could configure a lower key limit or eviction policy and
accept different behavior. No throughput result is assigned to a
killed process.

### Reproduce

Use b62bf94 and the [application setup](flows.md#reproduction).
Build flows from this revision. Keep Redis on PATH. Use a dedicated
test environment with enough available memory. The optional ARM64
limit check intentionally exercises out-of-memory termination of
disposable servers only. It requires a local Debian trixie-slim image,
cgroup v2 and CPU IDs 0 through 2. Copy the same dynamically linked
binaries into bin, with only libc and libm dependencies. The client
links hiredis statically. The script removes its test containers.

```sh
export BIN=./bcache PYTHONPATH=bench/local
BLOCKS=9 SEED=1711 python3 bench/linux/sessions.py
# ARM64, Redis built with MALLOC=libc
BLOCKS=5 SEED=2741 python3 bench/linux/sessions.py
mkdir -p bin
cp ./bcache ./flows "$(command -v redis-server)" bin/
python3 bench/linux/session_cap.py 3
```

## What happens when sessions expire under load?

The paced trial starts with all keys present. Eight hiredis connections
each own a disjoint range. Every eighth request creates a replacement
under a new identifier. The old key's absolute deadline is 50 ms
before the scheduled replacement. Other requests randomly choose
GETEX refreshes, missing GETEX reads and conditional updates in a
5 to 1 to 1 ratio. All requests use Linux TCP with one outstanding per
connection. Each lane works through late arrivals without dropping any.
Latency starts at the intended arrival, including time spent waiting
on a previous reply or the client scheduler.

After the timed window, the client checks every value and remaining
lifetime, the absence of every retired key, exact database size,
expiration count and zero evictions. The server runs on CPU 1 with
the clients on CPUs 0 and 2. Measurements include loopback scheduling.
The cgroup limit covers only the server. Persistence is off.

On a [Xeon 6975P-C](https://github.com/armancharan/bcache/actions/runs/53220383148)
with server revision 2dd423c and Redis 8.12.2 with jemalloc, both
trials at 1,000,064 initial sessions and 48,000 scheduled requests/s
completed on bcache under 224, 256 and 320 MiB. Redis completed both
trials at 320 MiB and was OOM-killed in both at each smaller limit.
At 320 MiB median cgroup peaks were 201 and 300 MiB respectively,
with scheduled p99 of 141 and 383 µs. The window covered 2,097,152
requests over about 44 seconds, including 262,144 replacements.
An [earlier EPYC run](https://github.com/armancharan/bcache/actions/runs/53218647174)
on 9e5f537 found the same capacity boundary in three trials. It used
almost a full CPU per server at this rate. Neither run establishes
long-term capacity or a safe production limit.

With 917,504 initial sessions and a 256 MiB limit, both servers
completed all three rates on the Xeon. At 96,000 requests/s, Redis
had lower p99 at 155 µs against 263 µs for bcache. On an
[earlier EPYC 9V74](https://github.com/armancharan/bcache/actions/runs/53217196285)
both accumulated over one second of p99 delay at the same offered
rate. Each rate runs for 524,288 requests. Replay on the target host.

Build the current flows.c as [above](#reproduce), copy the three
executables into bin and use a disposable Docker host as described
there. These commands intentionally allow Linux to kill a test server.

```sh
python3 bench/linux/session_cap.py 2 paced
python3 bench/linux/session_cap.py 2 refill
```

Each paced row gives server, limit in MiB, initial count, seed, rate,
peak bytes, elapsed ns, scheduled p50 and p99, server CPU ns, then p99
service and p99 start delay in ns. The two component percentiles do
not sum to the end-to-end percentile. A killed server has no latency.

## What if two clients rotate the same identifier?

The throughput workload above uses independent keys. For a change of
identifier alone, `RENAMENX old new` moves the value and its existing
deadline in one command. An occupied destination returns zero and
leaves both entries intact. If two requests race from one source to
different free destinations, one succeeds and the other gets a
missing-key error. A transaction that watched the original key before
the move must abort instead of writing a stale copy back.

[The redis-py check](check_flows.py) exercises those outcomes on
standalone servers. It also sends a rename, verifies the effect from
another connection, and disconnects without consuming the reply.
Retrying against the absent source produces the same missing-key error
as a lost race. That error alone cannot establish who won. The test
checks the destination value and deadline using unique test keys.
Applications that reuse identifiers or permit concurrent revocation
need their own reconciliation rules. This check covers neither
failover nor atomic updates to additional records.
