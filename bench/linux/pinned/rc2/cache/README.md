# Random GET and SET over Linux TCP

With 50 connections, throughput depended on how many commands each
client could send together. With only one pending command, bcache was
slightly slower in all four jobs. With 256 commands per batch, bcache
handled over twice as many GETs and over three times as many SETs as
Redis in every job. Median server RSS was lower in all six cases.

## Longer 50-connection trials

[Seven paired blocks per job](https://github.com/armancharan/bcache/actions/runs/53349768414)
on two hosted Linux x86-64 runners. Each cell lists bcache followed
by Redis 8.12.2. Rates are medians in millions of commands per second.
The p99 columns show medians of redis-benchmark's latency reports in
microseconds. Larger batches increase the time a client waits for replies.

| Command | Depth | Xeon 6975P-C | p99 µs | EPYC 9V45 | p99 µs |
|---|---:|---:|---:|---:|---:|
| GET | 1 | 0.163 / 0.164 | 215 / 215 | 0.112 / 0.114 | 295 / 287 |
| SET | 1 | 0.164 / 0.165 | 207 / 215 | 0.111 / 0.114 | 295 / 287 |
| GET | 16 | 2.17 / 1.63 | 399 / 639 | 1.65 / 1.53 | 327 / 695 |
| SET | 16 | 2.00 / 1.48 | 463 / 671 | 1.58 / 1.42 | 399 / 751 |
| GET | 256 | 5.89 / 2.75 | 4,231 / 4,967 | 7.49 / 3.63 | 3,271 / 4,647 |
| SET | 256 | 8.13 / 2.22 | 1,383 / 4,007 | 9.20 / 2.58 | 1,391 / 3,671 |

Both servers ran on the same host within each pair. The server and a
single redis-benchmark 8.12.2 process ran on separate cores. Clients
used loopback TCP, 65,536 preloaded 16-byte keys, 128-byte values,
uniform random access and no persistence. Server order and case order
were shuffled per block. There were 262,144 requested commands at
depth one and 2,097,152 at each other depth. These remain short tests.
The [client](../../../client50.py) checks server command counts with an
allowance for outstanding requests, population, no misses and a sample
of writes. The rate comes from redis-benchmark. RSS comes from the
server's smaps_rollup after each case.

[Shorter trials](https://github.com/armancharan/bcache/actions/runs/53347345008)
used 65,536 and 262,144 commands respectively on two EPYC 7763 jobs.
The depth-256 SET ratios were 3.91× and 3.73×, compared with 3.66× and
3.56× above. Host and duration both changed. Do not attribute the
difference to duration alone.

## One connection and a transport reference

The two shorter jobs also ran a separate [client](../../../cache_mix.py)
that validates every reply, reads back every key and samples TTLs.
With 12-byte keys and 128-byte values without expiry, the depth-one
GET throughput ratios were 1.09× and 1.07×. SET ratios were 1.09× and
1.10×. At depth 16 a batch of 14 GETs and two SETs reached 1.11× and
1.18×. With SET EX 3600 at depth 256 the ratios were 3.48× and 3.68×.
Each sample issued 8,192 commands at depth one or 65,536 otherwise.
Single-connection p99 measures complete batches.

A [synthetic responder](../../../point.c) returns prepared bytes in the
same exchange pattern. For 128-byte GET at depth one without expiry
it reached 1.26× and 1.23× Redis. The reference skips command parsing,
data access and ordinary server scheduling. It illustrates the limited
room available in this particular exchange, without establishing a
universal limit. For added network delay see the
[session trial](../../../delay/README.md).

## Recheck

Run `python3 bench/linux/pinned/rc2/cache/report.py` at the repository
root. The report checks the [measured binary](../README.md) digest,
cases, sample counts and paired blocks. It prints the two shorter
jobs first, then the Xeon and EPYC longer jobs. Speed and RSS fractions
divide bcache medians by Redis medians. Joint wins count blocks in which
bcache was both faster and smaller. Replay ratios use Redis as the
denominator too.

To repeat in a disposable Linux checkout with Clang 19, Python 3.12,
the measured ./bcache and Redis 8.12.2 server and benchmark first on
PATH, run the following commands. They modify benchmark files in that
checkout to omit the historical third server and extend the sample counts.

```bash
set -euo pipefail
export PYTHONPATH=bench/local BLOCKS=7
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
clang-19 -O3 -Wall -Werror -shared -fPIC bench/linux/overlap.c -o overlap.so
clang-19 -O3 -Wall -Werror -shared -fPIC bench/linux/point.c -o point.so
sed -i '/^modes = /a del modes["base"]' bench/linux/client50.py
CACHE_REPLAY=1 python3 bench/linux/cache_mix.py | tee single
python3 bench/linux/client50.py | tee fifty
sed -i 's/65536 if depth == 1 else 262144/262144 if depth == 1 else 2097152/' bench/linux/client50.py
python3 bench/linux/client50.py | tee longer
```
