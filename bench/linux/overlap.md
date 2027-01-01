# Overlapping Linux TCP I/O with pipelined SET execution

## Overview

Keep the 64 KiB server read buffer. For producers with independent writes
and a throughput target, test two outstanding batches of 1,024 SETs on
one connection. The client can put the next batch into TCP while bcache
executes the first. This achieved 10.23 million SET/s, 3.94× Redis at
the same window. With four outstanding batches the ratio reached 4.03×.
The change is in the benchmark client. Server defaults are unchanged.

## Problem

Waiting after every batch leaves the server without work between requests.
Reading a large batch at once also delays the first OK. These costs have
different remedies. An earlier OK helps a streaming consumer, but it does
not establish that a batch finished earlier. Keeping more requests in
flight can hide transport time but increase individual completion times.

## Solution

[Native Xeon 6973P-C run](https://github.com/armancharan/bcache/actions/runs/53064202660),
nine randomized blocks, client CPU 0, server CPU 2. Rates in million SET/s.
Latency is for the whole bcache batch in microseconds. Ratios use
unrounded median rates. Both servers use exactly the same window per row.

| SETs per batch | Outstanding | Redis | bcache | Ratio | Mean µs | p99 µs |
|---:|---:|---:|---:|---:|---:|---:|
| 32 | 1 | 0.66 | 1.07 | 1.63× | 29.86 | 45.61 |
| 32 | 4 | 1.94 | 3.34 | 1.72× | 38.33 | 59.36 |
| 256 | 1 | 1.98 | 4.35 | 2.20× | 58.88 | 71.90 |
| 256 | 4 | 2.58 | 8.93 | 3.47× | 114.48 | 136.62 |
| 1,024 | 1 | 2.38 | 8.94 | 3.75× | 114.53 | 144.98 |
| 1,024 | 2 | 2.60 | 10.23 | 3.94× | 199.72 | 223.51 |
| 1,024 | 4 | 2.60 | 10.48 | 4.03× | 388.99 | 438.04 |

At 1,024 commands, going from one to two outstanding batches improved
throughput in eight of nine blocks. Four instead of two added just 2.5%
to median throughput while nearly doubling p99. At a fixed cap of 1,024
in-flight writes, four batches of 256 gave almost the same throughput as
one batch of 1,024. Choose based on how soon the producer needs results.

## Notes

The 16 KiB cap cut the mean time to first OK in the separate 1,024-SET
probe from 126.31 to 72.29 µs but increased completion from 127.12 to
159.60 µs. With two batches outstanding the cap reduced throughput to
8.18 million/s from 10.23. The cap lost all nine throughput blocks at
each 1,024-SET window. Leave the patch unapplied.

With four outstanding batches the original main thread was scheduled for
99.9% of elapsed time and took 95.3 ns of CPU per SET. At the measured
Redis rate, 10× would require 26.01 million/s, or about 38.4 ns per SET
on a single fully occupied thread. Hiding waits alone cannot close that
gap at the observed CPU cost. This estimate applies to this workload on
a shared runner. A useful next measurement is how much time the server
spends probing random keys versus parsing, writing and recording timings.

### ARM64 cross-check

In five M2 Pro LinuxKit blocks the original server went from 6.60 to
10.69 million SET/s with two 1,024-command batches in flight. Redis
went from 2.06 to 1.94 million under the same change. The 5.50× ratio
at two outstanding batches is host-specific. Mean batch latency on
bcache rose from 155 to 191 µs and p99 from 218 to 232 µs. Increasing
the window to four gave 9.21 million/s and 442 µs mean latency.
At two batches the smaller read cap lost to the original in all five
blocks (8.73 million/s). The main thread used about 99.9% of one CPU
for the original two-batch run. This VM shared the host with other work.

### Method

The [previous pipelined SET experiment](pipeline-set.md) waited for the
entire batch before sending more. Here a single native client thread
sends up to a fixed number of batches, waits for the oldest complete
response, verifies it and sends the next. No extra socket or writer
thread is needed. Only independent writes may be sent ahead. A client
requiring the previous reply to decide its next write cannot do this.
The cap bounds in-flight work and the number of ambiguous outcomes if
the connection breaks. No retries are attempted.

The alternative server uses [overlap.patch](overlap.patch) on a007e57.
It limits a non-TLS Linux client read to 16 KiB instead of 64 KiB,
reusing the existing event loop, parsing and backpressure. Earlier replies
can travel while later SETs execute. More reads, sends and partial
frames can also add work. The patch affects other plaintext commands,
so this is an isolated experiment.

Both servers and Redis 8.12.2 get identical RESP2 bytes over persistent
loopback TCP with TCP_NODELAY and persistence off. One client and each
server main thread are pinned to separate Linux sibling groups. Each
fresh server starts with 262,144 keys. The trace samples 12-byte names
with replacement, using a distinct eight-byte binary value for each SET.
Each block randomizes case and server order. Each case warms up for 16
batches, then sends 262,144 SETs. A second connection reads back every
distinct changed key after timing. A short send, missing reply, wrong
byte or wrong final value fails the trial.

Rates include filling and draining the window. Batch latency starts
before send and ends after all replies in that batch are verified.
CPU time comes from the server main thread's Linux schedstat counter.
The separate probe reads the first five bytes before receiving the
rest and is excluded from throughput comparisons. [Block data](overlap.csv)
uses nanoseconds, with zero first_ns for runs without the probe.
We report medians of per-block statistics. The p99 for 1,024 commands
has only 256 samples per block and is exploratory.

### Reproduce

Use a disposable tree at 72b8b3f with Blood 0.0.19, Clang 19, Python
3.12+ and Redis 8.12.2 including redis-cli on PATH. The harness needs two
allowed CPUs with different thread_siblings_list entries.

```sh
export BLOOD_CC=clang-19 PYTHONPATH=bench/local
blood check .
blood --frozen build --release bcache.main -o base
git apply bench/linux/overlap.patch
blood check .
blood --frozen build --release bcache.main -o bcache
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
clang-19 -O3 -Wall -Werror -shared -fPIC bench/linux/overlap.c -o overlap.so
python3 bench/linux/check_pipeline_set.py
python3 bench/linux/check_bulk.py
python3 bench/linux/check_ready.py
python3 bench/linux/check_overlap.py
BLOCKS=9 python3 bench/linux/overlap.py
```

The client patch is only for loading the common harness. ARM used
BLOCKS=5. The separate ARM ordering test checks GET, conditional SET,
sequence numbers, fragmented requests and TCP half-close with multiple
batches outstanding. Ten targeted Blood tests passed on the ARM trial
server covering slow readers, partial pipelines, accounting and logging.

[Follow-up measuring CPU per SET and varying the active key set](set-cpu.md)
