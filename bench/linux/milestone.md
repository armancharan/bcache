# Linux TCP milestone

## Overview

The selected server has the source of 3615270. It gathers short keys
before comparison and reuses validated lookups on live EX/PX renewals.
It retains groups of 32. The headline comparison uses this server on both
hosts. All tests used Redis 8.12.2, loopback TCP and no persistence.

* Single connection, 18 cache cases. All had higher median throughput
  and lower median total RSS on both hosts. Twelve met the conservative
  check and three reached 2× on both. Some depth-one leads are under 2%.
* Fifty connections, six additional cases. Both hosts won on throughput
  and RSS at depths 16 and 256. At depth one x86 throughput lagged by
  about 2–3% with 21% lower RSS. One workload, SET at depth 256, exceeded
  2× on both. No workload reached 10×.

These workloads are deliberately different. Use the row matching the
application. A deep pipeline needs many independent commands ready to
issue. It also increases the time for a complete batch.

## Problem

The 32-command path cannot engage on a lone 16-command pipeline. Testing
a smaller group on a single connection alone could hide regressions with
many simultaneous clients. The first [locality](locality.md) and
[expiry](renew.md) experiments also used different CPUs, so gains from
those comparisons cannot be multiplied.

## Solution

Compare 3615270 and [16-command probes](short-probe.patch) with Redis
in matched blocks on [AMD EPYC 9V45](https://github.com/armancharan/bcache/actions/runs/53069276848)
and ARM64 Linux on M2 Pro. Each block shuffles server and case order.
The [one-connection traces](short.csv) label the selected build prior
and the experiment short. [Method and thresholds](cache.md). RSS is
the fraction of Redis resident memory. Wins require faster and smaller
in the same block. Mixed means 14 GETs and two SETs.

| Bytes | EX | Command | Depth | x86 speed | RSS | Wins | arm speed | RSS | Wins |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 8 | no | GET | 1 | 1.037× | 85.4% | 5/5 | 1.002× | 88.1% | 2/5 |
| 8 | no | GET | 16 | 1.105× | 85.4% | 5/5 | 1.103× | 88.2% | 5/5 |
| 8 | no | MIXED | 16 | 1.120× | 85.4% | 5/5 | 1.072× | 88.2% | 5/5 |
| 8 | no | SET | 1 | 1.049× | 85.4% | 5/5 | 1.017× | 88.3% | 3/5 |
| 8 | no | SET | 16 | 1.166× | 85.4% | 5/5 | 1.147× | 88.2% | 5/5 |
| 8 | no | SET | 256 | 2.528× | 85.4% | 5/5 | 2.454× | 88.1% | 5/5 |
| 128 | no | GET | 1 | 1.045× | 83.4% | 5/5 | 1.017× | 89.9% | 4/5 |
| 128 | no | GET | 16 | 1.159× | 83.4% | 5/5 | 1.069× | 89.9% | 5/5 |
| 128 | no | MIXED | 16 | 1.058× | 83.4% | 5/5 | 1.039× | 89.8% | 5/5 |
| 128 | no | SET | 1 | 1.055× | 83.4% | 5/5 | 1.024× | 89.9% | 4/5 |
| 128 | no | SET | 16 | 1.159× | 83.4% | 5/5 | 1.172× | 89.8% | 5/5 |
| 128 | no | SET | 256 | 2.580× | 83.4% | 5/5 | 2.390× | 89.8% | 5/5 |
| 128 | yes | GET | 1 | 1.056× | 79.7% | 5/5 | 1.058× | 85.3% | 5/5 |
| 128 | yes | GET | 16 | 1.081× | 81.4% | 5/5 | 1.128× | 85.8% | 5/5 |
| 128 | yes | MIXED | 16 | 1.123× | 78.3% | 5/5 | 1.084× | 85.3% | 5/5 |
| 128 | yes | SET | 1 | 1.041× | 79.9% | 5/5 | 1.033× | 85.3% | 5/5 |
| 128 | yes | SET | 16 | 1.137× | 78.3% | 5/5 | 1.107× | 85.3% | 5/5 |
| 128 | yes | SET | 256 | 3.304× | 79.1% | 5/5 | 2.806× | 85.2% | 5/5 |

### Fifty connections

[Raw samples](client50.csv) label the selected build base and the
experiment candidate. Median million commands/s and median of the
p99s reported by redis-benchmark in milliseconds, bcache / Redis.
These p99s use the tool's own pipeline timing. The one-connection driver
times a complete batch. The two measures are not interchangeable.

| Host | Request | Depth | M/s | Speed | p99 ms | RSS |
|---|---|---:|---|---:|---|---:|
| EPYC | GET | 1 | 0.106 / 0.109 | 0.97× | 0.311 / 0.303 | 79% |
| EPYC | SET | 1 | 0.106 / 0.109 | 0.98× | 0.311 / 0.303 | 79% |
| EPYC | GET | 16 | 1.579 / 1.481 | 1.07× | 0.439 / 0.711 | 79% |
| EPYC | SET | 16 | 1.507 / 1.380 | 1.09× | 0.391 / 0.775 | 79% |
| EPYC | GET | 256 | 6.242 / 3.236 | 1.93× | 4.679 / 5.399 | 79% |
| EPYC | SET | 256 | 8.738 / 2.545 | 3.43× | 1.567 / 3.567 | 79% |
| ARM | GET | 1 | 0.188 / 0.191 | 0.98× | 0.239 / 0.255 | 87% |
| ARM | SET | 1 | 0.188 / 0.184 | 1.02× | 0.239 / 0.311 | 87% |
| ARM | GET | 16 | 2.703 / 2.048 | 1.32× | 0.303 / 0.511 | 89% |
| ARM | SET | 16 | 2.621 / 1.691 | 1.55× | 0.359 / 0.623 | 89% |
| ARM | GET | 256 | 8.738 / 2.913 | 3.00× | 2.735 / 5.007 | 85% |
| ARM | SET | 256 | 9.709 / 2.222 | 4.37× | 1.631 / 5.511 | 89% |

The shorter probe improved one-connection SET EX at depth 16 from
599k to 691k/s on x86 and 357k to 393k/s on ARM. Under 50 connections
it lost both plain GET and SET throughput at depth 16 in four of five
x86 blocks and all five ARM blocks. It often improved p99. At depth
256 x86 GET throughput fell from 6.24M to 5.83M/s. Keep it experimental.

## Notes

The stock client uses 65,536 preloaded 16-byte keys and 128-byte
values. Each case issues 65,536 commands at depth one or 262,144 for
pipelines. The [driver](client50.py) seeds the client RNG, checks server
call counts, size, no misses and a sample of written values. It measures
total RSS after each client run. The separate one-connection trace
compares every reply and all final values. Five blocks on each host.
The client used CPU 0, server CPU 2 on x86 or 1 on ARM. Results include
client limits and shared host variability.

[Four ARM threads](client50-four.csv) produced repeated identical rates
at different depths and high client CPU. Treat those as inconclusive.
With [four separate ARM processes](client50-split.csv), the selected
build reached 1.08× Redis GET and 1.11× SET at depth one but had worse
slowest-process p99 (471 vs 423 and 487 vs 447 µs). Wall time includes
startup through final drain, with 12 or 13 connections per process and
four times the command count. The reported p99 is the maximum of four
client reports. Compare only within this control.

### Reproduce

Use the [toolchain](locality.md#notes) with redis-benchmark 8.12.2.
Build 3615270 as base and 0a737a4 as bcache. Use the current benchmark
scripts and compiled client libraries in the same directory.

```sh
export PYTHONPATH=bench/local
CACHE_TRIAL=short BLOCKS=5 python3 bench/linux/cache_mix.py
BLOCKS=5 python3 bench/linux/client50.py
python3 bench/linux/cache_report.py bench/linux/short.csv prior
# ARM controls need four client CPUs distinct from the server.
CLIENT_THREADS=4 BLOCKS=5 python3 bench/linux/client50.py
CLIENT_THREADS=4 CLIENT_SPLIT=1 BLOCKS=5 python3 bench/linux/client50.py
```

### How much could faster lookup alone buy?

On ARM, a blocking TCP responder received every batch and returned
precomputed bytes. It skipped parsing, lookup, mutation, statistics and
the normal event loop. With the same client and socket settings it reached
1.14–1.23× Redis at depth one, 1.27–1.55× at depth 16 and 4.17–5.02× at
depth 256. This is an empirical reference for this exchange pattern, not
a universal speed limit. It makes a general 2× claim from lookup changes
alone implausible for short requests in this environment.

[Selected server replay](transport-selected.csv) and [short-probe replay](transport.csv)
use candidate for the tested server and replay for the synthetic responder.
They are separate paired runs. For each build install it as bcache and run

```sh
clang-19 -O3 -Wall -Werror -shared -fPIC bench/linux/point.c -o point.so
CACHE_REPLAY=1 BLOCKS=5 python3 bench/linux/cache_mix.py
```

Before recommending a deployment, run a sustained workload from a
separate host with an application client. Include misses, skew, variable
payloads, expiry churn, eviction, reconnects and the target durability
policy. Compare throughput at a fixed tail-latency budget with error
counts and memory pressure. These short runs do not establish those
outcomes or full [command parity](../../LIMITS.md).
