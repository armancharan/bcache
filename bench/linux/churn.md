# Does memory come back after a burst?

## Overview

On [one Linux Xeon 6975P-C](https://github.com/armancharan/bcache/actions/runs/53150299886),
an explicit `MEMORY PURGE` released at least 136 MiB in each of ten
bcache runs after a large, temporary increase in value size. Values,
expiry status and key count survived. Reclaiming space costs time
during the command and when the dataset grows again.

```text
Resident memory · 32,768 live keys · median of ten runs
After shrinking to 64 bytes per value and waiting one second
bcache 0fa007b  █████████████████████████████▊  149.1 MiB
Redis 8.12.2    █████████████████████████████▉  149.6 MiB

Immediately after MEMORY PURGE
bcache 7346faf  █████████████████████████████▊  149.0 MiB
bcache 0fa007b  ██▌                              12.8 MiB
Redis 8.12.2    ███▋                             18.2 MiB
```

## Problem

A smaller logical dataset can leave free space inside the allocator.
Before 0fa007b, bcache answered OK without requesting reclamation.
The old and new builds both peaked at about 149 MiB here. A purge
cannot make that working set fit in a smaller machine.

## Solution

On glibc Linux, `MEMORY PURGE` calls `malloc_trim(0)` synchronously.
Other builds retain their former behavior. No periodic trim runs
and the command still returns OK if no pages are released. The
existing ACL for `memory|purge` controls access.

| Server | First purge + PING, median | Worst of ten | Repeat, median | Regrowth CPU per SET |
|---|---:|---:|---:|---:|
| bcache 7346faf | 0.38 ms | 0.41 ms | 0.09 ms | 963 ns |
| bcache 0fa007b | 5.12 ms | 6.68 ms | 0.14 ms | 1,155 ns |
| Redis 8.12.2 | 11.96 ms | 14.36 ms | 0.12 ms | 1,133 ns |

The first trim delayed the next reply. Regrowth consumed 20% more
process CPU per SET than keeping the pages. Prefer a quiet period
after a sustained contraction. A short dip before another burst
may be a poor time to purge. These samples give no upper bound on
the pause for a larger heap.

## Notes

Five shuffled blocks, two scenarios and three fresh servers per
scenario. The Python driver uses RESP2 loopback TCP, no persistence,
batches of 32 commands and no CPU pinning. Redis uses jemalloc 5.3.0.
bcache uses glibc 2.39. The baseline is labelled `bcache` and 0fa007b
is `candidate` in the [phase data](churn.csv) and [purge data](purge.csv).

Each of eight turns replaces an eighth of the key names and rewrites
all values. Half have alternating EX and PX renewals. One scenario
holds each value size steady. The other rotates through eight sizes
from 48 to 1,024 bytes. Both keep 282 bytes of key and value per
entry on average. On the eighth turn of the rotating case bcache
used 19.2 MiB RSS versus 22.1 MiB for Redis. The driver then inflates
entries to 4,096–4,098 bytes including keys, shrinks them, waits a
second, issues two purges with an immediately following PING, and
regrows the original size distribution.

A second connection checks every live value, deleted names, DBSIZE
and sampled TTLs after each phase. The driver rechecks live data
after the pair of purges. The separate Blood test checks WATCH,
absolute expiry, transaction replies, malformed requests and ACL
denial. RSS and PSS come from smaps_rollup. VmHWM is approximate.
The process CPU clock includes socket handling and background work
during writes but excludes the separate full readback. Python client
pacing makes this a memory experiment. The large synchronized shrink
is deliberately severe. Other heaps and idle intervals can differ.

### Reproduction

Use a disposable checkout of 0fa007b with Blood 0.0.19, Clang 19 and
Redis 8.12.2 on PATH. The [runner](churn.py) needs Linux procfs.

```sh
set -eu
export BLOOD_CC=clang-19 CC=clang-19 PYTHONPATH=bench/local
export BCACHE="$PWD/bcache" REDIS_SERVER="$(command -v redis-server)"
blood check .
blood --frozen build --release bcache.main -o bcache
blood test -k 'purging allocator pages' --timeout 180
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
git restore --source=7346faf -- package.blood process.c src/settings/config.blood src/settings/start.blood src/keyspace/memory_command.blood tests/recount_tests.blood
blood check .
blood --frozen build --release bcache.main -o base
BIN=./base CANDIDATE=./bcache BLOCKS=5 python3 bench/linux/churn.py
```
