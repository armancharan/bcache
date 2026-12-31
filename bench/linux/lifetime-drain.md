# Serving a competing TCP client after direct SETs

## Overview

The [server-owned Linux prototype](lifetime-set.md) can reuse the existing
selective drain. Keep the 64-record idle budget. This is an experimental
patch for one trusted local writer, 256 registered keys and eight-byte
values. The default server is unchanged.

## Problem

The first TCP command used to pay for every dirty key. Even a GET of
one key waited for 256 SETs to enter the database. Revocation and
application have different requirements. The server needs to stop
the producer before observing the committed values, but a simple GET
only needs its own key applied before it can return.

## Solution

Apply lifetime-drain.patch after lifetime-set.patch. Closing the grant
still visits every cell and races the writer's existing commit CAS.
For a standalone eligible DB-zero GET or SET, move its dirty record to
the front and apply it before normal command execution. An unrelated
request advances the oldest pending record. The unconsumed suffix stays
sorted. Between socket checks apply at most 64 more records when idle.
A new grant, pipeline, DBSIZE or other ineligible command requires the
remaining records first. The direct client and mapping layout are unchanged.

## Notes

Median loopback microseconds across 31 randomized blocks per build.
Each arrow compares full drain with selective drain at 64. The first
command targets key 255 after one direct SET per key. The same TCP client
then requests key 250 and finally DBSIZE, waiting for each reply.
Total is measured per sequence. Inserts start after FLUSHDB and updates
overwrite populated keys. All 256 values are checked after each sequence.

| Linux host | First command | First reply | Through DBSIZE | First reply wins |
|---|---|---:|---:|---:|
| x86-64 | GET after inserts | 64.0 → 35.8 | 120.8 → 87.7 | 31/31 |
| x86-64 | GET after updates | 92.9 → 56.7 | 160.7 → 128.9 | 29/31 |
| x86-64 | SET after inserts | 69.0 → 42.7 | 140.1 → 108.2 | 31/31 |
| x86-64 | SET after updates | 67.7 → 49.9 | 139.1 → 111.3 | 28/31 |
| ARM64 v8.4 client | GET after inserts | 164.6 → 90.3 | 316.6 → 219.0 | 30/31 |
| ARM64 v8.4 client | GET after updates | 151.0 → 83.0 | 300.3 → 194.5 | 31/31 |
| ARM64 v8.4 client | SET after inserts | 145.0 → 84.6 | 291.6 → 198.7 | 31/31 |
| ARM64 v8.4 client | SET after updates | 141.8 → 82.5 | 290.8 → 197.5 | 30/31 |

Some delay moves downstream. On x86 after updates starting with GET,
DBSIZE alone took 30.3 → 37.4 µs. An eight-record budget reduced the
second GET to 28.7 from 32.6 µs but pushed DBSIZE to 50.5 µs. It also
lost to 64 on median total time in all four x86 cases. A clean open grant
gave a first GET of 36.9 µs with 64. The dirty case still has room to improve.
These Python socket timings include scheduling, reply verification and
client overhead. Cases have fixed order within a server, so compare modes
within each row. No sustained-load, p99 or Redis comparison is implied.

Direct loops used 65,536 seeded random handles, first writes then checked
reads, excluding grant setup and handoff. Median ns/op for GET and SET
were 2.22 → 2.22 and 3.81 → 3.81 on x86, 2.91 → 2.90 and
10.71 → 10.90 on ARM v8.4. Generic ARM runs were noisier. GET after
updates took 253 → 140 µs then 148 → 99 µs on repeat. Generic direct
SET took 13.02 → 13.36 and 11.97 → 12.74 ns. Small regressions on ARM
cannot be excluded.

### Evidence and reproduction

[Raw nanoseconds](lifetime-drain.csv) include arm and repeat (generic
M2 Pro LinuxKit VM client), lse (same VM with client -march=armv8.4-a)
and native ([AMD EPYC 9V74 hosted run](https://github.com/armancharan/bcache/actions/runs/53052887902)).
Loop rows store total write then read times. Plain has no open grant,
clean has an open grant without writes. Modes full, default and small
select full drain, 64 and 8 in a single benchmark binary.

Follow the [direct SET build](lifetime-set.md) at 9c0f901, adding
these two commands before building. The second patch is only for
benchmark controls. Use the x86 compiler wrapper and dispatch client
on x86. With the uninstrumented client run the checks below in place
of lifetime_set.py, then run the instrumented death checks as before.

```sh
git apply bench/linux/lifetime-drain.patch
git apply bench/linux/drain-controls.patch
# After the release server and client builds
"$BLOOD_CC" -O3 -Wall -Werror -I. -pthread bench/linux/check_lifetime_drain.c -o draincheck
./draincheck
python3 bench/linux/lifetime_drain.py
```

Both architectures passed the forced partial-drain ordering check,
producer death with 256 commits, TCP override followed by regrant,
server death after the first reply, stale handles on restart, competing
GET races and instrumented post-commit deaths. Loopback timing cannot
guarantee records were still pending at SIGKILL. Server death invalidates
the volatile mapping. Recovery means safe rejection and fresh binding,
with no persistence or automatic replay of ambiguous writes.

See [sparse grant experiments](lifetime-scan.md) for the cost of closing all cells.
