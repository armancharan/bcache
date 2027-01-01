# A competing write under memory pressure

## Overview

A client can stop sending while it still expects replies. In this test,
another connection could complete its write in **15 of 15 trials** on
each Linux host after e416e1b, up from **5 of 15** on e5b1109.
[Pressure observations](half-close-pressure.csv) ·
[Native x86-64 run](https://github.com/armancharan/bcache/actions/runs/53102395980)

## Problem

At the normal 512 KiB reply budget the server pauses execution. After a
half-close it may still have megabytes of commands to process, including
an unfinished transaction. That input counts toward the memory limit.
Waiting for the client to read before finishing the commands can keep
another writer out of memory.

## Solution

After observing EOF, allow a client retaining at least 1 MiB of input
to run while pending output stays below 1 MiB. The check occurs between
batches. A batch or a single large reply can cross the threshold. Ordinary
clients retain the normal budget. Admission retries retain their own limit.

The test uses a 4 MiB cache limit, a receiver with a small socket buffer,
120, 150 or 180 GETs of a 7,990-byte value, then MULTI and 100 SETs
of 20,000 bytes without EXEC. A peer fills the cache until a write returns
OOM. The slow client half-closes its socket. After 100 ms the peer tries
a 20,000-byte write. Then the client drains all replies and an independent
connection checks the final state. Both builds returned the expected GETs.
At 120 GETs all transaction writes were queued. At 150 and 180 they
received OOM replies. No transaction value became visible.

| Host | Unread GETs | Peer writes before → after | Median total RSS after peer write, KiB |
|---|---:|---:|---:|
| Xeon 6975P-C | 120 | 5/5 → 5/5 | 12,648 → 12,764 |
| Xeon 6975P-C | 150 | 0/5 → 5/5 | 12,668 → 12,992 |
| Xeon 6975P-C | 180 | 0/5 → 5/5 | 12,496 → 13,452 |
| ARM64 VM | 120 | 5/5 → 5/5 | 10,992 → 10,992 |
| ARM64 VM | 150 | 0/5 → 5/5 | 10,828 → 11,260 |
| ARM64 VM | 180 | 0/5 → 5/5 | 10,820 → 11,708 |

## Notes

RSS includes the process, buffers and successful peer write. The increase
at 180 GETs was 956 KiB on x86 and 888 KiB on ARM. These are samples
with one slow reader. Many simultaneous half-closes could cost more.

Using the [same 18 TCP workloads](compatibility.md) with e5b1109 as
prior and e416e1b as compat yielded these median ratios. Higher throughput
and lower batch p99 and RSS are better.

| Run | Throughput vs prior | p99 vs prior | RSS vs prior | Throughput vs Redis | RSS vs Redis |
|---|---:|---:|---:|---:|---:|
| [x86](half-close.csv) | 1.001× | 0.993× | 1.002× | 1.075× | 0.833× |
| [ARM](half-close.csv) | 1.011× | 0.974× | 0.999× | 1.111× | 0.856× |
| [ARM repeat](half-close-repeat.csv) | 1.011× | 1.026× | 1.000× | 1.077× | 0.858× |

ARM batch p99 for the non-expiring 128-byte mixed case rose 60% in
the first run and 12% in the repeat. The largest repeat regression
was 79% for 8-byte GETs at depth 16. The largest x86 increase was
2.3%. These results leave tail latency uncertain. On both hosts 17
of 18 cases had better median throughput and RSS than Redis in the
first comparison. Two cleared 2× on both.

For the pressure probe, use the client setup from the linked comparison.
Run `PYTHONPATH=bench/local BIN=./bcache python3 bench/linux/check_half_close.py`.
The old build should exit unsuccessfully. To reproduce the measurements,
alternate the order of the two binaries for five blocks.
