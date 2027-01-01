# Short expiry pipelines on Linux

## Overview

In the [isolated EPYC 7763 job](https://github.com/armancharan/bcache/actions/runs/53115557360),
e923960 improved depth-16 SET EX throughput by 20.3% over #57 and cut
batch p99 by 13.0%. It won all nine focused blocks and all nine in a
separate 18-case run (+21.1%). Plain SET recovery remains open.

| Depth 16, 128 bytes | SET/s | Batch p99 µs | Main CPU ns/SET | RSS MiB |
|---|---:|---:|---:|---:|
| #56 | 343k | 66.4 | 1894 | 19.45 |
| #57 | 342k | 66.1 | 1929 | 19.39 |
| Isolated | 411k | 57.5 | 1415 | 19.53 |
| Redis 8.12.2 | 294k | 75.4 | 2394 | 24.95 |

[Focused samples](isolated-focused.csv) · [18 cases](isolated-cache.csv) ·
[50 clients](isolated-50.csv)

The isolated build used 21.7% less RSS than Redis here, about 0.14 MiB
more than #57. Across 18 EPYC cases the median ratios against Redis
were 1.135× throughput and 0.831× RSS. Against #57 they were 0.997×
and 1.004×. These are shared-runner loopback measurements.

- Plain 8-byte SET at depth 256 measured 3.628 M/s versus 3.710 for #57
  and 3.708 for #56. The prior 4% loss between the two baselines did
  not repeat. The candidate itself lost 2.2% against #57.
- Plain 128-byte SET at depth 256 lost 0.7% and the 50-client version lost
  2.0% against #57. The latter p99 rose from 2.655 to 2.887 ms.
- Expiry depth 256 lost 2.1% in the focused comparison and 1.4% in the
  wider run. On the ARM VM, depth 16 gained 11.3%, plain 8-byte throughput
  was flat and expiry depth 256 lost 4.0% against #57.

## Problem

The [earlier experiment](renewal-cost.md) measured a 24% throughput
gain at depth 16 against #56 on EPYC. It used the older deadline code.
The #57 baseline checks deadlines ahead of writes but requires at least
32 frame widths in the buffer. Shorter pipelines still pay for individual
lookups and deadline parsing. A separate concern was the 4% drop for
8-byte plain SET at depth 256 in the previous five-block comparison.

## Solution

Only the expiry handler changes. Keep the full 32-slot probe for long
runs. For 8–31 frame widths already buffered, look up each key into
the existing array and mark the first unused slot missing. This stops
the ordered writer before it touches that frame. Each candidate still
needs matching framing, unit, deadline text and a live row. The first
mismatch resumes ordinary parsing. No waiting for more bytes or added
per-key storage.

## Notes

The initial variants changed the probe loop shared by plain SETs.
On EPYC the span and timing variants gained 24.7% and 25.3% respectively
over #56 in the focused expiry test but lost 6.8% and 4.3% on plain
8-byte SET. We chose the narrower implementation to keep plain code
unchanged. Different jobs cannot establish how much that choice helped.
A stable dedicated host is the next check for the remaining plain loss.

### What changed between runs

In the [first Xeon 8573C trial](https://github.com/armancharan/bcache/actions/runs/53111910714)
the bounded loop alone (span) improved expiry depth 16 by 29.4% over
#57. At depth 256 plain 8-byte SET lost 0.5% and 50-client SET lost 4.1%.
A single word copy for 8-byte overwrites (word) lost 1.4% and 6.0% on
those plain controls. Discarded.
[Focused](spans-focused.csv) · [18 cases](spans-cache.csv) · [50 clients](spans-50.csv)

The [second Xeon 8573C trial](https://github.com/armancharan/bcache/actions/runs/53113093494)
inlined the shared lookup so the plain caller can retain a compile-time
bound of 32 (fixed). A second build also checks whether command details
are needed before branching on the deadline (timing). This keeps slow
logging and timing for each command. Both gained 13% on expiry depth 16.
The timing build gained 3.5% on plain 8-byte SET and 2.6% on 50-client
SET, though only four of nine 50-client blocks beat #57. Baseline speed
varied between jobs, so we compared span and timing directly.
[Focused](specialized-focused.csv) · [18 cases](specialized-cache.csv) · [50 clients](specialized-50.csv)

The [paired EPYC run](https://github.com/armancharan/bcache/actions/runs/53114111804)
uses nine shuffled blocks for every comparison.
[Focused](finalists-focused.csv) · [18 cases](finalists-cache.csv) · [50 clients](finalists-50.csv)

### Reading the data

The first two native jobs used five blocks for the 18 cases.
Use ratios of medians within each run. Compare the same shuffled traces,
server and client pinned to separate cores, persistence disabled, 65,536
seeded keys, loopback TCP, Redis 8.12.2. A single client checks all replies
and verifies final values from a second connection. The 128-byte expiry
workload refreshes EX 3600. Depth 16 sends 4,096 batches. Depth 256 sends
256 batches. Reported latency is batch p99, memory is post-trace process
RSS and CPU is main-thread scheduled time per command.

- [Nine focused blocks](spans-focused.csv) and [five 18-case blocks per host](spans-cache.csv).
- [50-client controls](spans-50.csv) use redis-benchmark on plain 128-byte
  values and check command counts and misses.
- [ARM VM sweep](spans-depth.csv) compares span with #57 on SETs and rounds 65,536 down
  to complete batches. Compared with #57, depth 7 was +0.3%, 8 was +8.5%,
  15–17 gained 11–13%, 24 gained 19%, 31 gained 22%, 32 was −0.4%.
  Every sampled depth from 8 through 31 won all five blocks. These are
  Linux VM observations on Apple silicon.

The isolated build passed pipeline, expiry, half-close, shutdown, readiness,
bulk, overlap, decimal and socket mode checks on both platforms, plus 19
focused Blood tests on ARM. The expiry check covers all short lengths and
holds back the final four bytes while another client reads both sides of
the boundary. A disposable build that sent write eight to row seven failed
that peer read. Full release qualification remains open.

### Reproduction

Use the [toolchain](locality.md#notes) and
[isolated comparison workflow](https://github.com/armancharan/bcache/commit/907939d8c4e94e6624b049d3495418006d596082).
Build a97c4e6 as base, b06ec33 as current and e923960 as bcache
(labelled isolated). Earlier trial labels correspond to span (8106b7f),
word (dc3cebb), fixed (eb2c53f) and timing (3f4dc46). The workflow adds
the current control to the ordinary cache and 50-client drivers.

```sh
export PYTHONPATH=bench/local BIN=./bcache
python3 bench/linux/check_renew.py
BLOCKS=9 python3 bench/linux/renewal_cost.py base current bcache
python3 bench/linux/cache_report.py bench/linux/isolated-cache.csv isolated current 9
python3 bench/linux/cache_report.py bench/linux/isolated-cache.csv isolated redis 9
```

[Follow-up on compiler output, alignment and plain SET performance](codegen.md).
