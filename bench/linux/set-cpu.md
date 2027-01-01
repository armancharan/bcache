# CPU cost of pipelined Linux TCP SETs

## Overview

Keep the existing server. Neither trial consistently improved throughput.
With four outstanding batches of 1,024 random overwrites, the baseline
achieved 2.95× Redis on [AMD EPYC 9V45](https://github.com/armancharan/bcache/actions/runs/53065754192)
and 4.78× in an ARM64 Linux VM. Neither achieved 38 ns of main-thread
CPU per command, even on 256 hot keys. The EPYC run used a shared GitHub
runner, so comparisons with earlier Xeon runs cannot isolate code changes.

## Problem

Ten times the measured EPYC Redis random rate requires 25.53 million
SET/s. At full utilization one execution thread has 39.16 ns per SET.
The baseline took 132.62 ns. For hot keys the corresponding budget
tightens to 32.04 ns. CPU cost and wall throughput both matter.

## Solution

[Ahead](set-ahead.patch) checks the eligible prefix before interleaving
writes with command timers. [Spans](set-spans.patch) exposes constant
lengths to the compiler for common RESP comparisons and eight-byte copies.
Each patch applies independently to d26498b. The benchmark branch changes
no server defaults.

Median million SET/s, with baseline main-thread CPU in ns/SET.
Window means commands per batch × outstanding batches.

| Linux | Keys | Window | Redis 8.12.2 | Base | Ahead | Spans | Base CPU |
|---|---|---|---:|---:|---:|---:|---:|
| EPYC | Random | 256 × 4 | 2.54 | 7.53 | 6.79 | 7.59 | 132.76 |
| EPYC | Random | 1024 × 1 | 1.72 | 6.28 | 6.57 | 6.89 | 143.63 |
| EPYC | Random | 1024 × 4 | 2.55 | 7.54 | 7.21 | 7.53 | 132.62 |
| EPYC | Hot | 1024 × 4 | 3.12 | 17.51 | 16.70 | 17.36 | 57.04 |
| ARM64 | Random | 256 × 4 | 2.07 | 10.42 | 10.55 | 10.95 | 95.64 |
| ARM64 | Random | 1024 × 1 | 1.75 | 7.58 | 7.65 | 7.76 | 103.37 |
| ARM64 | Random | 1024 × 4 | 2.36 | 11.27 | 11.22 | 12.09 | 88.60 |
| ARM64 | Hot | 1024 × 4 | 2.60 | 15.28 | 14.71 | 15.23 | 65.34 |

Spans won only four of nine paired EPYC blocks in each random case
and three of five on ARM. For random 1024 × 4 it used 132.79 ns on
EPYC and 82.63 ns on ARM. Ahead used 138.48 and 89.02 ns respectively.
Both lost hot throughput in at least eight of nine EPYC blocks.

[Instrumented baseline](set-profile.patch), EPYC, 1024 × 4, three
blocks, median elapsed ns per command in full groups.

| Keys | Hash and slot | Collision loop | Row header | Key check | Overwrite incl. accounting | Separate clock control |
|---|---:|---:|---:|---:|---:|---:|
| Random | 44.2 | 5.5 | 15.3 | 48.2 | 38.0 | 22.0 |
| Hot | 7.4 | 1.8 | 1.3 | 4.1 | 36.2 | 21.8 |

The same key length and hash algorithm produced very different times
when the working set changed. Test overlapping independent slot, row
and page loads next, keeping full key verification. Even matching hot
CPU cost would leave a gap. Avoid attributing the entire first stage
to hashing or adding instrumented durations to predict throughput.

EPYC used client/server CPUs 0/2 and ARM 0/1. Both trials passed the
pipeline SET checks on both hosts. ARM also ran the added binary header
boundary cases, bulk, ordered window, backpressure and ten targeted
Blood tests on each candidate. The native job ran the latter Python
bulk, window and readiness checks on Spans only.

## Notes

[Per-block results](set-cpu.csv) and [instrumented totals](set-profile.csv).
Rates and CPU costs are separate medians. Ratios divide median rates.
The server main thread and client were pinned to separate logical CPUs
with distinct sibling lists. CPU is the change in main-thread Linux
schedstat runtime divided by the number of SETs. It excludes client CPU,
background threads and time off CPU. The wall rate includes window fill
and drain. Batch p99 measures send to final reply, including queuing.
Neither statistic measures latency of an individual synchronous request.

Each block shuffled server order and replayed the same shuffled cases on
each server. One loopback TCP connection sent 262,144 RESP SETs per case
with 12-byte keys and changing 8-byte binary values. The table started
with 262,144 keys. Random draws sampled that full range with replacement.
Hot draws used the same indices modulo 256. A 16-batch warmup preceded
each measurement. The client checked every OK inside timing and read back
all touched keys over another connection afterwards. Snapshots were off,
with no AOF. This measures plain overwrites on a warm table. Inserts,
persistence, cross-host traffic and multi-client contention need separate
evidence.

The profiling build times four lookup stages and the entire overwrite
stage for complete 32-command groups. Divide each duration by commands.
These elapsed times include instrumentation, stalls and scheduling noise.
The clock control times a separate loop of 32 reads and is neither a
subtractable overhead nor a hard lower bound. No profile build contributes
to the comparison. Both candidates retain keyed hashing, full key checks,
ordered mutations, per-command clocks, stats, and fallback dispatch.
Validating ahead can charge extra work to the first command's timing.

### Reproduce

Use a disposable checkout at 9b0819b and the [overlap prerequisites](overlap.md#reproduce).
Run from the repository root with assertions enabled.

```sh
set -e
export BLOOD_CC=clang-19 PYTHONPATH=bench/local
blood check .
blood --frozen build --release bcache.main -o base
for variant in ahead profile spans; do
    git apply "bench/linux/set-$variant.patch"
    blood check .
    blood --frozen build --release bcache.main -o "$variant"
    git apply -R "bench/linux/set-$variant.patch"
done
cp spans bcache
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
clang-19 -O3 -Wall -Werror -shared -fPIC bench/linux/overlap.c -o overlap.so
BIN=./ahead python3 bench/linux/check_pipeline_set.py
python3 bench/linux/check_pipeline_set.py
python3 bench/linux/check_bulk.py
python3 bench/linux/check_overlap.py
python3 bench/linux/check_ready.py
BLOCKS=9 SET_CPU=compare python3 bench/linux/overlap.py
BLOCKS=3 SET_CPU=profile python3 bench/linux/overlap.py
```
