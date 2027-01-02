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

## Compact locations and size-aware member pages together

[Five fresh blocks](https://github.com/armancharan/bcache/actions/runs/53229522280)
on another Ubuntu 24.04 EPYC 9V74 runner, with the same Redis version and
allocator. B is 71e3489. The common cases compare both changes with
541cee8. The sweep isolates page sizing against 1ae9e9a (compact locations
already enabled). Each row uses the same logical dataset across servers.
Do not compare absolute RSS between suites, as the key counts differ.
Rates and batch p99 use the same units as above. Deltas are against the
indicated bcache baseline, never against Redis.

```text
common          B 541cee8  Redis     B/R rate    B/R p99    ΔRSS   Δrate   Δp99
counter    28.88  30.39  30.57     0.81/0.80    101/103   -5.0%   +0.8%   -0.4%
hash/1024  44.60  47.88  44.36     0.58/0.56    137/140   -6.8%   -0.5%   +2.1%
hash/8     36.96  36.63  38.54     0.61/0.63    130/124   +0.9%   +1.1%   -3.5%
list/8     29.46  29.91  28.43     0.63/0.65    129/124   -1.5%   +1.4%   +0.6%
set/1024   32.50  35.55  32.01     0.57/0.57    140/139   -8.6%   +1.0%   +2.0%
set/8      24.79  25.07  22.46     0.60/0.65    132/126   -1.1%   -0.4%   -0.2%
str1024    58.70  58.80  71.78     0.50/0.46    147/161   -0.2%   -0.3%   -0.1%
str16      31.31  33.71  37.82     0.83/0.77     96/109   -7.1%   +0.4%   -0.9%
ttl128     42.16  42.98  54.52     0.72/0.64    109/122   -1.9%   +0.1%   +0.0%
zset/1024  24.48  24.58  30.40     0.54/0.51    147/163   -0.4%   -1.2%   +0.8%
zset/8     24.82  25.03  23.84     0.58/0.59    139/133   -0.9%   +0.8%   +1.9%

sweep           B 1ae9e9a  Redis     B/R rate    B/R p99    ΔRSS   Δrate   Δp99
hash/1024  32.32  34.46  32.55     0.61/0.58    127/133   -6.2%   -0.6%   -0.5%
hash/1536  34.89  42.61  39.48     0.60/0.56    127/141  -18.1%   +0.6%   +0.1%
hash/3072  32.80  35.82  39.46     0.61/0.57    129/144   -8.4%   -0.3%   +2.8%
hash/640   30.57  30.48  32.54     0.61/0.58    127/130   +0.3%   +1.5%   -3.8%
hash/8192  30.16  31.47  32.48     0.62/0.58    123/132   -4.2%   -0.2%   -0.0%
set/1024   24.31  26.30  24.21     0.60/0.60    129/134   -7.5%   -0.8%   -1.7%
set/1536   25.13  25.26  30.21     0.59/0.58    132/141   -0.5%   -0.7%   +0.3%
set/3072   23.61  24.30  30.14     0.60/0.58    136/139   -2.8%   -0.1%   +3.9%
set/640    24.38  24.34  28.36     0.59/0.58    131/139   +0.2%   -0.7%   -1.0%
set/8192   22.12  22.88  24.21     0.61/0.60    135/132   -3.3%   -0.4%   +4.9%

```

The combined build used less loaded RSS than Redis in six common cases.
After updates, the eight-member set also crossed over (24.79 MiB vs
25.48 MiB). No case reached half of Redis's memory. On the sweep, two
640-member cases grew slightly and batch p99 rose 4.9% for 8,192-member
sets. The sweep uses 768, 512, 384, 192 and 64 keys for 640, 1,024,
1,536, 3,072 and 8,192 members respectively.

An [earlier comparison](https://github.com/armancharan/bcache/actions/runs/53227871590)
also tried smaller row chunks. Those increased RSS for 3,072- and
8,192-member sets. A blanket 4 KiB page limit wastes space when a
second wide entry cannot fit. The final rule limits growth only when
at least 16 entries of the incoming size would fit. A single additional
2 KiB hash-value check on x86 measured 42.89 MiB vs 42.77 MiB before
both changes and 49.75 MiB for Redis.

To repeat from a disposable checkout at 71e3489, follow the setup above
through the build of base, then run the following.

```sh
git restore --source=1ae9e9a -- src tests
blood check .
blood --frozen build --release bcache.main -o parent
git restore --source=71e3489 -- src tests
blood check .
blood --frozen build --release bcache.main -o bcache
BLOCKS=5 SEED=7411 python3 bench/linux/density.py
BLOCKS=5 SEED=8051 MEMBER_SWEEP=1 BUILDS="parent bcache redis" python3 bench/linux/density.py
```
