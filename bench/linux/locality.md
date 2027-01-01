# Overlapping random key loads on Linux

## Overview

Keep the short-key change in b419ec5. With 1,024 random SETs per batch
and four outstanding batches it beat the prior build in all nine
[Xeon Platinum 8573C blocks](https://github.com/armancharan/bcache/actions/runs/53067051193)
and all five ARM64 Linux VM blocks. The gain over bcache was 10% and
22% respectively. Against Redis 8.12.2 that gives 4.46× and 5.43×.
These are TCP loopback throughput results for a specific workload.

## Problem

A slot points to a row which points to a page containing the key.
Branching immediately on each variable-length comparison can stall
subsequent independent loads. The [CPU profile](set-cpu.md) suggested
testing this separately from the cost of issuing scattered slot reads.

## Solution

For keys of 8 through 16 bytes, gather the first and last eight bytes
of each candidate before deciding any matches. Their union covers every
byte. This needs two temporary arrays totaling 512 bytes per active group
and no per-key storage. Keep exact length checks, the ordinary collision
and rehash search, and the original comparison for all other lengths.
Only lookup changed. The same probe also serves GET, MGET and MSET.
No replies, writes, statistics or expiry checks are combined by this edit.

The slots trial splits slot loads from hashing. Both applies that change
alongside key gathering. Median million commands/s from the
[paired runs](locality.csv). Each row uses identical traffic across servers.

| Host | Window | Keys | Redis | Before | Slots | Keys only | Both |
|---|---|---|---:|---:|---:|---:|---:|
| Xeon | 256 × 4 | random | 1.83 | 7.17 | 8.01 | 7.84 | 8.18 |
| Xeon | 1024 × 1 | random | 1.48 | 6.18 | 6.59 | 6.49 | 7.05 |
| Xeon | 1024 × 4 | random | 1.84 | 7.47 | 8.20 | 8.22 | 8.85 |
| Xeon | 1024 × 4 | hot | 2.01 | 12.02 | 12.23 | 12.48 | 12.55 |
| ARM | 256 × 4 | random | 2.12 | 9.33 | 9.27 | 10.87 | 10.50 |
| ARM | 1024 × 1 | random | 1.67 | 7.06 | 7.69 | 7.91 | 7.54 |
| ARM | 1024 × 4 | random | 2.31 | 10.31 | 7.93 | 12.56 | 12.15 |
| ARM | 1024 × 4 | hot | 2.61 | 15.21 | 15.08 | 15.42 | 14.96 |

For saturated 1024 × 4 random traffic, main-thread CPU fell from 133.72
to 121.50 ns/SET on Xeon and 96.85 to 79.51 ns/SET on ARM. With these
Redis rates, 10× permits only 54.23 and 43.22 ns respectively assuming
full CPU utilization. Median batch p99 moved from 666 to 630 µs on Xeon
and 656 to 374 µs on ARM. Each large block contains just 256 batches.
Treat tails as exploratory. Separating slots helped Xeon but regressed
saturated ARM in isolation. The extra pass stays experimental.

## Notes

Same [window method and setup](set-cpu.md#notes) including 262,144
preloaded 12-byte keys, 8-byte binary overwrites and no persistence.
A forced-collision test covers every byte of 7–17 byte names in current
and migrating tables. Extending the optimization to 17 in a disposable
negative control failed this test. The selected build passed 12 targeted
Blood tests on ARM and pipeline, bulk, ordered-window and readiness
checks. The wider random string parity test found 37 differing replies
out of 8,175 on the original, selected and combined builds. The first is an
INCREX BYFLOAT applied delta near the 64-bit integer limit. Full Redis
parity is unresolved.

Reproduce in a disposable checkout of 4dc31aa using the
[CPU trial prerequisites](set-cpu.md#reproduce).

```sh
set -e
export BLOOD_CC=clang-19 PYTHONPATH=bench/local
blood check .
blood --frozen build --release bcache.main -o base
for variant in slots keys both; do
    git apply "bench/linux/locality-$variant.patch"
    blood check .
    blood --frozen build --release bcache.main -o "$variant"
    git apply -R "bench/linux/locality-$variant.patch"
done
cp both bcache
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
clang-19 -O3 -Wall -Werror -shared -fPIC bench/linux/overlap.c -o overlap.so
for bin in slots keys both; do
    BIN="./$bin" python3 bench/linux/check_pipeline_set.py
done
BLOCKS=9 SET_CPU=locality python3 bench/linux/overlap.py
BLOCKS=5 python3 bench/linux/cache_mix.py
```

Use five locality blocks on ARM. The original locality run used d2d7da9,
before the additional collision test and the mixed-trace client function.
The cache sample uses 4dc31aa and a separate runner.
