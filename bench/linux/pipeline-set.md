# Pipelined SET over Linux TCP

## Overview

The [bulk trial](bulk.md) already probed 32 independent keys at a time.
The next question was how much work remained per command once those rows
were known. These experiments compare the same TCP protocol and record
the cost of transporting the same bytes with precomputed replies.

## Problem

After overlapping the lookups, the server still parsed similar frames,
tested write conditions, updated access metadata, timed each command
and emitted replies individually. Combining SETs into one MSET would
change visibility, errors, statistics and replies. Skipping writes to
repeated keys would lose changes and potentially LFU accesses.

## Solution

The first variant (prefix, 98a53c7) consumes a verified prefix of a
32-frame probe. It checks the command and key length, the delimiter
and value length between key and value, and the final CRLF. The probe
already verified each key. Values are binary-safe. Each existing text
row must qualify for the ordinary same-size overwrite. The code writes
in order, updates the access tick and runs the existing per-command
timing, histogram and slow-log machinery. Only counters with no
intermediate observer are accumulated. A mismatch resumes normal
execution at the first unconsumed frame.

The fast path requires space for all 160 reply bytes and no expiry,
rehash, special text forms, watched or traced keys, pending expiry
effects or LFU policy. It inherits the plain-command checks, including
persistence and transaction limits. No new persistent per-key memory
is required. Inserts and variable layouts can still pay for speculation.

The second variant (grouped, 3f65880) copies up to eight identical OK
frames at a time after applying the verified prefix. It also skips
speculative probes when the first two SETs address the same key, so
the existing repeat handler can take over. These two edits were tested
together. Each successful SET still emits five reply bytes.

## Notes

### First test

The [first native run](https://github.com/armancharan/bcache/actions/runs/53060538939)
on AMD EPYC 9V74 measured 1,024 random overwrites at 535.6 µs for Redis,
194.7 for the previous bcache and 159.0 for prefix. Prefix won all nine
blocks against both controls. Its median block p99 fell from 242 to 209 µs
and main-thread CPU time from 172 to 137 ns per SET versus the previous
build. However, 256 writes to one key went from 39.3 to 43.6 µs, losing
all nine blocks. That regression motivated the second variant.

On the M2 Pro LinuxKit ARM64 VM, prefix improved 1,024 random writes from
239.7 to 214.2 µs in the first trial but won only three of five blocks.
In the seven-block rerun the old build, prefix and grouped took 195.2,
200.1 and 197.1 µs respectively, versus 596.7 for Redis. Grouped improved
64-byte overwrites from 66.9 to 54.6 µs, but its one-key median regressed
from 42.0 to 57.7 µs despite winning four of seven blocks. Treat the VM
results as noisy, with no established overall ARM improvement.

### Paired test and the effect of placement

The [unconstrained Xeon 6975P-C run](https://github.com/armancharan/bcache/actions/runs/53061063914)
included both implementations. For 1,024 random keys, Redis took 529.1 µs,
the previous build 194.7, prefix 166.1 and grouped 168.1. But even replay
had two clusters near 14 and 52 µs. For 256 hot-key writes the grouped
median of 31.1 µs was below the 35.9 µs replay median. And 256 writes
to a single key took 24.3 µs on the previous build versus 49.6 on grouped.
The large swings make it unsafe to rank variants using these medians alone.
A preceding attempt stopped at the build step because the separate prefix
tree needed its own Blood check. No timings from that attempt are included.

### Fixed-placement decision

Keep grouped for further testing. The [fixed-placement run](https://github.com/armancharan/bcache/actions/runs/53061718312)
used the same Xeon 6975P-C model, with the client on logical CPU 0 and
each server main thread or replay thread on CPU 1. Linux reported distinct
sibling groups. These are shared virtual CPUs. Times are µs per pipeline
across nine randomized blocks.

| Pipeline | Redis 8.12.2 | Previous | Prefix | Grouped | Replay | Redis / grouped |
|---|---:|---:|---:|---:|---:|---:|
| 32 random | 47.73 | 36.99 | 36.10 | 36.07 | 30.79 | 1.32× |
| 256 random | 176.12 | 66.71 | 60.56 | 60.74 | 34.99 | 2.90× |
| 1,024 random | 466.89 | 168.39 | 143.82 | 142.99 | 50.14 | 3.27× |
| 256 over 256 hot keys | 139.57 | 59.90 | 53.46 | 53.25 | 34.93 | 2.62× |
| 256 on one key | 130.28 | 49.56 | 53.04 | 48.70 | 34.95 | 2.68× |
| 256 with 64-byte values | 142.50 | 65.48 | 60.08 | 59.51 | 39.96 | 2.39× |
| 256 alternating sizes | 134.80 | 66.43 | 66.72 | 66.14 | 37.23 | 2.04× |
| 256 inserts | 133.25 | 77.97 | 78.76 | 77.58 | 34.88 | 1.72× |

At depth 1,024 grouped beat Redis and the previous build in all nine
blocks. Previous → grouped p99 was 192.4 → 165.3 µs (Redis 497.9).
CPU time per command fell from 135.0 to 111.6 ns. The bulk of the gain
came from prefix. The main reason to prefer grouped is recovery on the
single-key case, beating prefix and the old build in all nine blocks.
Treat sub-percent differences on mixed sizes and inserts as inconclusive.

A 10× win at depth 1,024 would require 46.69 µs, below even the
50.14 µs observed replay time. The next useful experiment is overlapping
socket work with execution or reducing transport costs, while measuring
the same placement and preserving per-command accounting.

### Method

Each server starts fresh with 262,144 twelve-byte keys and eight-byte
values. With persistence disabled, a native client sends one entire RESP2
pipeline over loopback with TCP_NODELAY and verifies every reply before
sending the next batch. Each block randomizes server order and uses the
same prebuilt trace across modes. Untimed reads on a second connection
verify all distinct changed keys after each case. Primary cases sample
keys with replacement, changing values on every SET. The 64-byte and
alternating 8/64-byte cases cycle through 1,024 shuffled keys after warming
all of them. The insert case writes 69,632 distinct new keys including
warmup. These three cases run last in fixed order. No shared memory is used.

Warm up 16 batches. Measure 2,048 batches at depth 32 or 256 batches at
depth 256 and 1,024. Each reported mean and p99 is a median of per-block
statistics for the **whole pipeline**. With 256 samples, the p99 is
sensitive to a few scheduling delays. CPU is main-thread schedstat time
per SET. Replay is an optimistic TCP reference that reads the requests
and returns known bytes without a database, parser or server event loop.
Its CPU field is blank. It is neither a cache nor a hard lower bound.
[Raw results](pipeline-set.csv) use nanoseconds and identify the mode,
host, trial, block and key domain. Compare only within a trial and host.

### Reproduction

Use Linux, Blood 0.0.19, Clang 19 and Redis 8.12.2 with redis-server and
redis-cli on PATH. Start in a clean disposable checkout at 1781404 with
the listed commits available. Each tree requires its own Blood check.

```sh
export BLOOD_CC=clang-19 PYTHONPATH=bench/local
for pair in 0e3da02:base 98a53c7:prefix 3f65880:bcache; do
  dir=$(mktemp -d)
  git archive "${pair%:*}" | tar xf - -C "$dir"
  dest="$PWD/${pair#*:}"
  (cd "$dir" && blood check . && blood --frozen build --release bcache.main -o "$dest") || exit 1
done
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
clang-19 -O3 -Wall -Werror -shared -fPIC bench/linux/point.c -o point.so
python3 bench/linux/check_pipeline_set.py
python3 bench/linux/check_bulk.py
python3 bench/linux/check_ready.py
SET_COMPARE=1 SET_TRIAL=1 BLOCKS=9 python3 bench/linux/bulk.py
```

Use seven blocks for paired ARM. To reproduce the first trial, build
98a53c7 as bcache and omit SET_COMPARE. Use nine blocks for x86 or five
for ARM. The client-only patch supports the Python harness on Linux.

On ARM, both variants passed the pipeline checks, including 5,408 writes
with dirty count and latency histogram verification, conditional commands,
expiry replacement, WATCH, slow logging, LFU and a same-size invalid
command. The grouped variant also passed the readiness check, RESP2/3
bulk checks and 14 selected Blood tests covering pipelines, monitoring,
eviction, accounting and slow readers. These are targeted checks.

For fixed placement add `BULK_CPUS=0,1` to the paired benchmark command
on hosts where those CPUs are allowed and in different sibling groups.
The native paired and fixed runs also ran check_pipeline_set.py and
check_bulk.py for grouped. The unconstrained native trial preceded the
additional LFU and invalid-command tests.

See [bounded TCP overlap](overlap.md) for the follow-up on multiple outstanding batches.
