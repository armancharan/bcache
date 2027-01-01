# Faster lookups, slower listings

## Overview

The [trial](mget-groups.patch) improved an isolated eight-key MGET in
nine of nine paired blocks. It lost all seven comparisons on a batched
[listing workload](flows.md). The server stays unchanged.

## Problem

The listing is an eight-key MGET with one duplicate and one miss.
bcache used less server CPU per listing than Redis but delivered fewer
listings per second at depth 16. Would starting independent lookups
together and writing the RESP length prefix in one piece help?

## Solution

The trial reads eight initial slots before checking full keys. Collisions
and incremental migration can use the normal search. An expiry can move
the last row into the hole. In that case the trial drops pending row
numbers and continues one key at a time. A new test disables active
expiry, checks the number of keys, reads an expired key twice alongside
the final key, and checks that exactly one key disappeared.

On [a shared Xeon 6975P-C](https://github.com/armancharan/bcache/actions/runs/53158279044)
the unmodified server and trial had the following medians against
Redis 8.12.2. Each row uses the same clients and placement for all three
servers, persistence off, Linux loopback TCP.

| Work per second, thousands | bcache | Trial | Redis |
|---|---:|---:|---:|
| [MGET, keys requested](read-controls.csv) | 802 | 830 | 768 |
| [Listings, operations](read-flow.csv) | 525 | 506 | 558 |
| [SET, 50 clients, depth 1](read-inproc.csv) | 258 | 260 | 240 |
| SET, 50 clients, depth 256 | 8,439 | 7,585 | 2,263 |
| SET EX, 50 clients, depth 256 | 7,595 | 7,498 | 1,612 |

The first row uses one client sending four MGETs per batch, 128-byte
binary values and 32,768 expiring keys. Every MGET includes a miss and a
duplicate. Each batch has 32 key positions, including misses and repeats.
The client checks every byte. Each trace warms up on 128 batches, then
times 4,096 batches. Nine shuffled blocks also cover 8, 384 and 1,024
bytes, individual GETs in batches of 32 and 32-key MGETs.

The second row uses eight hiredis connections, batches of 16 MGETs
and 65,536 expiring keys. Server CPU fell from 1,521 to 1,381 ns per
listing. Batch p99 rose from 427 to 449 µs. Redis took 1,696 ns of CPU
and 402 µs at p99. A server CPU saving alone does not establish an
end-to-end win. Scheduling and client work remain possible explanations.

## Notes

The [first EPYC experiment](https://github.com/armancharan/bcache/actions/runs/53156479623)
tested both ideas separately and together with different seeds and a
deadline guard. Its 8.6% combined gain on the first row shrank to 3.5%
on the Xeon with a row invalidation guard. The two trials differ in
several respects, so neither isolates the effect of CPU model.

The [50-connection controls](inprocess.md) and [mixed traffic](read-mixed.csv)
use seven shuffled blocks. The plain deep SET median fell 10.1%, with
losses in five of seven pairs. These commands never call MGET. The
measurements do not establish the cause. Mixed traffic throughput
changed by less than 1% in all four shapes. The CSVs consistently use
`bcache` for unmodified, `trial` for patched and `redis` for Redis.
In the workflow log the patched executable was called `bcache` and
the unmodified executable was called `base` or `candidate`.

### Reproduction

Use a disposable checkout of this benchmark revision. Follow the
[Linux build steps](inprocess.md#reproduce) through service.so.
Use redis-py 6.4.0 for protocol checks and the Redis 8.12.2 source
tree for hiredis. The larger receive buffer is only for these traces.

```sh
set -eu
cp bcache base
git apply bench/linux/mget-groups.patch
blood check .
blood --frozen build --release bcache.main -o bcache
sed 's/buf\[8192\]/buf[65536]/' bench/linux/overlap.c | \
  clang-19 -x c -O3 -Wall -Werror -shared -fPIC - -o read_trace.so
export BUILDS="base bcache" BIN=./bcache BCACHE="$PWD/bcache" PYTHONPATH=bench/local
python3 bench/linux/check_reads.py
blood test -k 'MGET keeps order' --timeout 180
BLOCKS=9 OFFSET=1917 BATCHES=4096 python3 bench/linux/reads.py
HI="$REDIS_SRC/deps/hiredis"
clang-19 -O3 -Wall -Wextra -Werror -pthread -I"$HI" bench/linux/flows.c "$HI/libhiredis.a" -o flows
CANDIDATE=./base BLOCKS=7 SEED=912 python3 bench/linux/flows.py
BLOCKS=7 MODES="base bcache redis" python3 bench/linux/inprocess.py
for n in 4 32; do
  clang-19 -O3 -DLANES=$n -Wall -Wextra -Werror -pthread -I"$HI" bench/linux/cache_client.c "$HI/libhiredis.a" -o cache-$n
done
CANDIDATE=./base SEED=1917 BLOCKS=7 PIN_ALL=1 python3 bench/linux/mixed.py
```
