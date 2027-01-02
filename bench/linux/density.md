# Resident memory at equal contents

[Linux x86-64 run](https://github.com/armancharan/bcache/actions/runs/53226325136)
on a GitHub-hosted Ubuntu 24.04 AMD EPYC 9V74 runner. Medians over seven
shuffled blocks. Each sample starts a fresh server. RSS includes startup,
allocator slack and resident code, measured via smaps_rollup immediately
after loading. The first three columns are MiB. Rates are millions of
commands per second and p99 is microseconds per 64-command batch.
B is bcache dbac50f, parent is 541cee8, R is Redis 8.12.2 with jemalloc.
Deltas compare B with parent using unrounded medians.

```text
Case          B  Parent      R    B/R rate   B/R p99    ΔRSS   Δrate   Δp99
counter    28.72  30.41  30.55   0.75/0.78   105/109   -5.6%   +3.5%   -2.1%
hash/1024  47.74  47.82  44.43   0.56/0.53   138/145   -0.2%   +0.4%   -3.0%
hash/8     36.79  36.68  38.47   0.55/0.59   144/130   +0.3%   -0.5%   -0.9%
list/8     29.39  29.89  28.32   0.56/0.63   142/128   -1.7%   -0.2%   +2.0%
set/1024   35.48  35.54  31.97   0.54/0.56   148/145   -0.1%   -0.6%   +1.9%
set/8      24.72  25.02  22.42   0.53/0.61   142/132   -1.2%   +0.3%   -2.2%
str1024    58.64  58.86  71.73   0.48/0.45   156/166   -0.4%   -0.2%   +1.7%
str16      31.27  33.70  37.79   0.77/0.76   103/115   -7.2%   -0.5%   -1.1%
ttl128     42.11  42.98  54.50   0.67/0.62   116/129   -2.0%   -0.9%   -1.9%
zset/1024  24.45  24.46  30.23   0.51/0.49   156/168   -0.0%   -1.2%   +3.1%
zset/8     24.72  25.02  23.89   0.53/0.59   147/137   -1.2%   +0.5%   -3.9%
```

The change saves four bytes per entry location. Most savings show up on
many short keys. One KiB strings require 48 MiB just for raw values,
already more than half of Redis's RSS. No compression or deduplication.
The 128-byte expiry case took 4.5% more server CPU per command than
parent. Timing includes client generation and verification and can be
client limited. These short loopback tests cannot establish unchanged
production latency or peak memory during growth.

## Reproduce

Use a disposable Linux checkout with Blood 0.0.19, clang-19, at least
two allowed CPUs and a Redis 8.12.2 source tree built with
`make redis-server`. Set REDIS_SRC to its absolute path. Run from the
repository root with the measured source and this harness.

```sh
set -eu
export CC=clang-19 BLOOD_CC=clang-19 PYTHONPATH=bench/local
export PATH="$REDIS_SRC/src:$PATH" BIN=./bcache BCACHE="$PWD/bcache"
export REDIS_SERVER="$(command -v redis-server)"
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
HI="$REDIS_SRC/deps/hiredis"
clang-19 -O3 -Wall -Wextra -Werror -I"$HI" bench/linux/density.c "$HI/libhiredis.a" -o density
git restore --source=541cee8 -- src tests
blood check .
blood --frozen build --release bcache.main -o base
git restore --source=dbac50f -- src tests
blood check .
blood --frozen build --release bcache.main -o bcache
BLOCKS=7 SEED=5137 python3 bench/linux/density.py
```

One hiredis traffic connection on loopback TCP, client and server pinned
to different logical CPUs. Keys are 12 bytes. Counters and 16-byte strings
use 393,216 keys each, 128-byte sessions use 196,608 with EX 3600, and
1 KiB strings use 49,152. Collections have 98,304 keys with eight elements
or 768 with 1,024. Hash and list values are 16 bytes. Field and member
names are eight bytes. Binary payloads are deterministic pseudorandom data.

Each timed phase issues 262,144 uniformly indexed operations with every
fifth operation a write. Counters increment, sessions refresh expiry,
set writes toggle membership while preserving member zero, sorted sets
change scores and other writes replace values. Every reply is checked,
then all elements are read back outside the timer. The harness checks key
counts, a sample TTL and zero expirations and evictions.

Each density line records seed, build, kind (enum order in density.c),
keys, elements per key, empty/loaded/post-traffic RSS in bytes, command
count, elapsed ns, server CPU ns and batch p99 ns.
