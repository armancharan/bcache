# What changes as a cache fills up?

## Overview

For two million expiring keys, bcache saved about 211 MiB of resident
memory. With 32 TCP clients sending individual requests it served 8%
more commands per second than Redis 8.12.2. With the same clients
sending batches of 16, it served 31% more and reduced p99 batch time
by 38%. The smaller workloads show why the size matters.

```text
2,097,152 keys · one outstanding request per connection

Server RSS in MiB                         Lower is better
Redis     ███████████████████████████▋    1,107.7
bcache    ██████████████████████▍           896.4

Throughput in thousands of commands/s     Higher is better
Redis     ███████████████████████▍          140.6
bcache    █████████████████████████▍        152.3
```

## Problem

A small hot cache can conceal the memory cost of more entries and the
cost of reaching data outside the CPU caches. How does the comparison
change while holding request count, value distribution and concurrency
fixed?

## Solution

Run the same [hiredis client](cache_client.c) over Linux loopback TCP
against fresh instances of both servers. Each client owns a disjoint
range. Approximately 80% of operations are hits, 10% misses and 10%
SET EX 3600 replacements. About 80% of requests target the hottest
eighth of the range. Values cycle through 64, 128, 256 and 1,024 bytes
and contain the key ID and version. Every reply and the final contents
of every key are checked. Setup and final readback are outside timing.

Each cell below shows **bcache / Redis**. Medians cover 14 runs per
server per row. Throughput counts commands. Latency measures one
complete request or batch on the client. RSS includes the whole server
after verification. The [raw samples](capacity.csv) also include server
CPU, p50, PSS and the footprint before loading.

| Keys | Depth | Thousands/s | p99 µs | RSS MiB |
|---:|---:|---:|---:|---:|
| 65,536 | 1 | 160.6 / 158.5 | 385 / 377 | 39.2 / 45.0 |
| 65,536 | 16 | 1,525.1 / 1,241.9 | 628 / 644 | 39.4 / 44.7 |
| 262,144 | 1 | 157.2 / 150.8 | 394 / 397 | 123.1 / 151.1 |
| 262,144 | 16 | 1,336.5 / 1,043.7 | 726 / 820 | 123.1 / 149.0 |
| 1,048,576 | 1 | 154.1 / 142.1 | 400 / 418 | 454.9 / 558.9 |
| 1,048,576 | 16 | 1,024.0 / 748.7 | 983 / 1,371 | 454.9 / 558.8 |
| 1,310,720 | 1 | 153.7 / 144.4 | 402 / 414 | 567.2 / 703.7 |
| 1,310,720 | 16 | 1,048.1 / 793.9 | 937 / 987 | 567.3 / 703.8 |
| 2,097,152 | 1 | 152.3 / 140.6 | 405 / 422 | 896.4 / 1,107.7 |
| 2,097,152 | 16 | 966.3 / 736.9 | 1,015 / 1,643 | 896.5 / 1,107.6 |

## Notes

Across 140 matched pairs, bcache used less RSS and PSS in all 140,
served more commands per second in 139 and had lower p99 in 119.
At 65,536 keys with individual requests, Redis won p99 in 13 of 14.
At 2,097,152 keys with batches of 16, the throughput advantage was
29% in [run one](https://github.com/armancharan/bcache/actions/runs/53174504660)
and 37% in [run two](https://github.com/armancharan/bcache/actions/runs/53176189442).
Ratios use unrounded medians. The paired counts describe these traces.
They are not probabilities for an unseen application.

Both shared Ubuntu 24.04 runners reported the same Xeon 6975P-C model.
Each server inherited CPU 1, with load generation on CPUs 0 and 2.
Persistence was disabled. Each block shuffled sizes and depths and
randomized server order for a common seed. Every timed run contained
524,288 commands. The number of operations per key falls with size.
These tests exclude network distance, peak memory while loading,
prolonged churn and contention for a shared key. The [rate limiter
example](calendar.md) shows a workload where Redis won.

### Reproduce

Use c612a10 with Blood 0.0.19 and the [Linux setup](inprocess.md#reproduce)
through client.dylib. Build Redis 8.12.2 and hiredis from the same source
tree and place redis-server on PATH. The second series changes only the
seed range in the driver. The default client sizes used by other
benchmarks are unchanged.

```sh
export HI="$REDIS_SRC/deps/hiredis" BIN=./bcache PYTHONPATH=bench/local CC=clang-19
python3 bench/linux/capacity.py
sed 's/range(4129, 4136)/range(5741, 5748)/' bench/linux/capacity.py > bench/linux/repeat_capacity.py
python3 bench/linux/repeat_capacity.py
```
