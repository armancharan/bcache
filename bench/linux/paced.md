# What happens when both servers get the same work per second?

## Overview

**[Longer follow-up](steady.md)** · The large ratios here describe the
first 131,072 commands after loading. At 80,000/s with jitter, the
median scheduled p99 ratio was 1.41× across 2,097,152 commands on
another runner of the same CPU model. Service p99 was nearly tied.

With 32 clients issuing individual requests on an AMD EPYC 9V74,
bcache had lower scheduled p99 than Redis 8.12.2 in 52 of 56
[matched comparisons](https://github.com/armancharan/bcache/actions/runs/53149177489).
Both servers completed the offered work. The biggest differences
appeared in the tail, while typical completion times were close.

```text
80,000 commands/s · jittered arrivals · all server threads pinned
Time from scheduled arrival to validated reply     Lower is better

          Median                       p99
Redis     ███▏   125 µs                ██████████████████████████████▎  1,211 µs
bcache    ███    119 µs                ██████▋                            269 µs
```

The 4.51× ratio above includes waiting at the client. Starting the
clock when the client actually begins the request gives 321 versus
161 µs at p99, a 1.99× ratio. RSS was 45.0 versus 36.4 MiB.
One of seven blocks went the other way, with scheduled p99 of
2.50 ms for Redis and 5.43 ms for bcache.

**At saturation the conclusion changes.** When each connection sent
its next request immediately, bcache reached 110,800 commands/s
against 106,620 on the same EPYC. Its p99 was worse in six of seven
blocks, with medians of 554 versus 540 µs. On the first host, a Xeon
8573C, bcache won unpaced p99 in seven of seven at 480 versus 500 µs.
Both unpaced comparisons used the main-thread placement.

Scheduled p99 in microseconds, with bcache first in each pair.

| Host | Server pinning | Arrivals | 60,000/s | 80,000/s |
|---|---|---|---:|---:|
| Xeon | Main | Even | 137 / 652 | 162 / 1,038 |
| EPYC | Main | Even | 148 / 817 | 197 / 1,139 |
| EPYC | Main | Jittered | 195 / 805 | 266 / 1,138 |
| EPYC | All | Even | 145 / 853 | 193 / 1,072 |
| EPYC | All | Jittered | 197 / 755 | 269 / 1,211 |

## Problem

A closed loop issues another request only after a reply. A slow server
therefore receives fewer requests per second. To ask how long the same
scheduled work takes, assign each request a due time. If the previous
request on that connection is still outstanding, keep its successor's
original due time. Finish every request, including the backlog.

## Solution

Use [the same hiredis mix](roundtrip.md) over Linux loopback TCP. Each
of 32 connections has at most one outstanding request. Each owns a
disjoint slice of 65,536 keys. Roughly 80% are GET hits, 10% misses
and 10% SET EX 3600. Binary values range from 64 to 1,024 bytes.
The clients check every reply, read back every key after timing and
check DBSIZE and a sample TTL. Each run includes 131,072 timed commands.
No persistence, shared memory or client retries.

Measure three intervals with a monotonic clock.

* Start lag covers time from the scheduled slot to the actual start,
  including late wake-ups and waiting for the previous reply.
* Service spans client request construction through reply validation.
  It includes the socket round trip and client scheduling.
* Total spans the scheduled slot through validation. Measure it per
  request. Adding the other two p99s would combine different requests.

Seven blocks shuffle the workloads and servers. Report medians of
per-block percentiles. The trial staggers arrivals evenly. The repeat
uses fresh traces and varies two factors independently. Jitter draws
a new uniform offset within each connection's period. Pinning at exec
keeps server helpers on the server CPU. In the original placement only
the server's main thread moves there after startup. Jitter preserves
one request per period per connection. It does not model arbitrary
bursts or contention for a shared key.

## Notes

The [trial](https://github.com/armancharan/bcache/actions/runs/53148051359)
also tried [sending single replies immediately](single-reply.patch).
With 32 unpaced clients and depth one, p99 fell from 480 to 330 µs.
But median latency rose from 241 to 270 µs and throughput fell from
127,410 to 117,380 commands/s. The throughput loss repeated in all
seven blocks. At 80,000 scheduled commands/s total p99 barely moved.
The server retains its existing scheduling.

[All 315 samples](paced.csv) include the candidate, unpaced controls
at depths one and 16, process CPU time, RSS and PSS. At depth 16
latency covers the whole batch. The CSV seed is the argument sent
to the client. A zero target denotes an unpaced run. The shared
runners can change scheduling and timer behavior. These short runs
do not establish production tail latency or isolate server time.

### Reproduction

Use the [round-trip build instructions](roundtrip.md#reproduction)
through compilation of cache-4 and cache-32. In a disposable checkout
run the repeat on the ordinary binary first.

```sh
BLOCKS=7 SEED=100 python3 bench/linux/mixed.py
export BLOCKS=1 RATES="60000 80000" PACED_ONLY=1
for seed in 100 101 102 103 104 105 106; do
  for mode in $(python3 -c 'import random,sys; print(*random.Random(int(sys.argv[1])).sample(range(4),4))' "$seed"); do
    PIN_ALL=$((mode/2)) JITTER=$((mode%2)) SEED=$seed python3 bench/linux/mixed.py
  done
done
```

For the three-way trial, keep the original binary alongside the patched one.

```sh
cp bcache base
git apply bench/linux/single-reply.patch
blood check .
blood --frozen build --release bcache.main -o bcache
unset PACED_ONLY PIN_ALL JITTER SEED
BIN=./base CANDIDATE=./bcache BLOCKS=7 RATES='30000 60000 80000' python3 bench/linux/mixed.py
```
