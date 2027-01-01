# Four cache operations through ordinary clients

## Overview

On a [shared Linux Xeon 6975P-C](https://github.com/armancharan/bcache/actions/runs/53155151483)
bcache used less resident memory than Redis 8.12.2 in all 56 paired
measurements. Session refresh in batches of 16 was the strongest
throughput result. Individual requests often had worse p99 latency,
even where bcache completed more work per second.

```text
Completed operations per second · batches of 16 · higher is better
Session    Redis    ████████████████████       1,003,000
           bcache   ██████████████████████████▌ 1,327,000
Profile    Redis    ████████████████████▊      1,041,000
           bcache   ██████████████████████▌    1,126,000
Listing    Redis    ███████████                  555,000
           bcache   ██████████▍                  519,000
Limiter    Redis    ██████████████▍              718,000
           bcache   ██████████████▎              716,000
```

## Problem

A SET microbenchmark leaves several questions open. Can a client
renew a session and read its previous contents? What happens when a
batch includes missing data or an error? Does concurrent use of a
single counter preserve the expiry window?

## Solution

[redis-py checks](check_flows.py) ran on x86-64 and ARM64 Linux.
Both servers passed all four flows on RESP2 and RESP3. These cover
conditional writes, absolute expiry preservation and deletion,
WATCH conflicts and a failed NX write, field expiry and overwrite,
mixed MGET results and a wrong-type error in the middle of a pipeline
and transaction. Twelve workers also incremented one counter 128 times
each. Every number appeared exactly once, only the first operation
installed expiry, and the deadline stayed fixed until the window reset.

The separate [timed client](flows.c) uses hiredis over RESP2. It measures
the following operations with eight concurrent connections.

* Session uses GETEX EX 3600 for roughly 80% of operations. The rest
  are SET XX EX 3600 GET, checking the previous binary value.
* Profile uses HMGET for a name, view count and absent field about
  80% of the time. The rest are HINCRBY on the view count.
* Listing uses one MGET with six distinct neighboring keys, a duplicate
  and a miss. One MGET counts as one operation.
* Limiter sends MULTI, INCR, EXPIRE NX and EXEC together on one shared
  key. This counts as one operation and includes four command frames
  even at depth one. It checks every counter result for uniqueness
  and per-connection order, the initial expiry and final state.

## Notes

Each cell shows **bcache / Redis**. Rates are thousands of operations
per second. Latencies are microseconds per completed batch, including
client generation and validation. RSS is MiB. Lower is better for
latency and memory. Medians of seven shuffled blocks.

| Operation | Depth | Thousands/s | p50 | p99 | RSS |
|---|---:|---:|---:|---:|---:|
| Session | 1 | 176 / 169 | 36 / 46 | 86 / 75 | 19.4 / 25.1 |
| Session | 16 | 1,327 / 1,003 | 94 / 129 | 153 / 187 | 19.4 / 24.8 |
| Profile | 1 | 171 / 167 | 37 / 46 | 87 / 74 | 22.8 / 31.2 |
| Profile | 16 | 1,126 / 1,041 | 111 / 117 | 192 / 202 | 22.8 / 32.0 |
| Listing | 1 | 161 / 155 | 53 / 50 | 81 / 80 | 19.4 / 25.2 |
| Listing | 16 | 519 / 555 | 247 / 222 | 433 / 404 | 19.3 / 25.2 |
| Limiter | 1 | 159 / 161 | 38 / 48 | 86 / 74 | 7.6 / 8.8 |
| Limiter | 16 | 716 / 718 | 129 / 176 | 273 / 247 | 7.6 / 8.9 |

[112 observations](flows.csv) · [driver](flows.py). Server and helpers
on CPU 1, clients on CPUs 0 and 2. Local TCP, closed loop, no
persistence. Each fresh server handles 262,144 timed operations.
Except for the limiter, each connection owns a disjoint eighth of
65,536 keys. Values or profile names contain 128 binary bytes.
All replies are checked and each private range is read back after
timing. RSS and PSS are sampled after validation. The limiter has
just one key, so its RSS mainly measures the process itself. These
synthetic tests exclude application logic, remote networks and
persistence. The [longer mixed run](steady.md) shows why short runs
may give a poor estimate of sustained latency.

### Reproduction

Use bcache 0731ca2 with the [Linux build steps](roundtrip.md#reproduction)
through client.dylib and Redis 8.12.2 on PATH. For the functional
check use redis-py 6.4.0 in an isolated Python 3.12 environment.

```sh
HI="$REDIS_SRC/deps/hiredis"
clang-19 -O3 -Wall -Wextra -Werror -pthread -I"$HI" bench/linux/flows.c "$HI/libhiredis.a" -o flows
BLOCKS=7 python3 bench/linux/flows.py
python3 bench/linux/check_flows.py
```
