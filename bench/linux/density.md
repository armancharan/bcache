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

## Compact sets on Linux

[Five shuffled blocks on an Intel Xeon 6975P-C](https://github.com/armancharan/bcache/actions/runs/53233227470)
on an Ubuntu 24.04 GitHub runner with Redis 8.12.2 and jemalloc 5.3.0.
Same single loopback TCP traffic connection, pipeline depth 64, 262,144
timed commands per sample and 80/20 mix as above. Each server in a block
gets the same seed and operations. After the timer, the driver checks
membership and SCARD for every set. The four RSS columns are total
loaded MiB, including startup. Smaller B/R means less memory relative to
Redis. Rates are millions of commands per second, p99 is microseconds
per batch. Deltas compare B to base using unrounded medians.

- Base is dc365ff.
- Int adds one-byte signed members and bounded dense bitmaps (37d9a8f).
- B also omits empty values from packed text sets (d145834).
- R is Redis. The tested trees acac7df and 736a64b match Int and B
  byte for byte after consolidating experimental commits.

```text
Case              Base    Int      B      R    B/R  B/R rate  B/R p99  Δrate    Δp99
counter          28.75  28.82  28.92  30.58  0.946  0.76/0.75  104/107   -0.6%   -0.1%
hash 8           36.90  36.89  36.96  38.64  0.956  0.57/0.62  138/125   -3.6%   -0.7%
list 8           29.37  29.49  29.61  28.41  1.042  0.59/0.63  134/122   -4.3%   +2.5%
local IDs 128    11.93  10.45  10.62  13.20  0.805  0.68/0.64  123/127   +0.0%   -1.0%
local IDs 512    11.26   8.68   8.76  12.70  0.690  0.71/0.63  114/131   +5.5%   -6.0%
local IDs 64     13.00  11.57  11.67  13.74  0.849  0.67/0.64  124/125   +1.5%   -5.3%
local IDs 8      18.75  18.01  18.18  15.68  1.159  0.65/0.66  126/116   +1.1%   +1.4%
sorted set 8     24.88  24.82  24.96  23.94  1.042  0.58/0.58  137/131   -2.6%   +1.2%
sparse IDs 128   21.28  21.29  21.39  24.52  0.873  0.62/0.59  141/147   -0.6%   +4.1%
text set 128     16.04  16.08  15.38  18.23  0.843  0.61/0.55  131/148   +6.9%   -7.7%
text set 64      16.49  16.65  15.91  18.50  0.860  0.63/0.59  126/132   +3.4%   -3.8%
text set 8       24.80  24.89  24.16  22.52  1.073  0.61/0.63  132/123   +0.9%   -1.2%
wide IDs 128     21.26  11.09  11.28  24.55  0.459  0.69/0.59  122/146  +10.0%  -12.0%
wide IDs 512     21.86   8.73   8.82  24.16  0.365  0.71/0.58  115/168  +14.2%  -16.8%
```

Only the two wide-ID cases fell below half of Redis's loaded RSS.
After updates, the 512-member wide case used 8.82 MiB vs 29.80 MiB.
Wide IDs cover a contiguous range starting at 5,000,000,000 plus
4,096 times the key index. Local IDs start at zero. Sparse IDs are
1,000,000,007 apart. Insertion permutes positions by multiplying by 73
modulo set size. Each of the 64-, 128- and 512-member integer cases
holds 1,572,864 members in total. All text sets hold 786,432 members.
Eight-element cases and counters use the same key counts as above.

Run-to-run timing varied. Comparing throughput within each matched seed
then taking the median gives −0.3% for hashes and −0.2% for lists,
versus −3.6% and −4.3% when comparing separate medians. The paired
change for sparse integers was −1.4% with +3.3% batch p99. Both wide
cases improved throughput versus base in every block. These rates include
driver work. The timed mix does not measure enumeration, promotion,
persistence, or single-request latency.

On a separate ARM64 Linux container with libc Redis, three blocks gave
7.01 vs 18.04 MiB at 512 wide IDs and 9.45 vs 18.80 MiB at 128.
The sparse case used 19.63 vs 18.83 MiB. Timing was unstable there.

To repeat on a disposable checkout of d145834, follow the setup at the
top of this file through compilation of the density client. Then run

```sh
git restore --source=dc365ff -- src tests
blood check .
blood --frozen build --release bcache.main -o base
git restore --source=37d9a8f -- src tests
blood check .
blood --frozen build --release bcache.main -o integers
git restore --source=d145834 -- src tests
blood check .
blood --frozen build --release bcache.main -o bcache
COMPACT_SWEEP=1 BLOCKS=5 SEED=9107 BUILDS="base integers bcache redis" python3 bench/linux/density.py
```

Kinds 8, 9 and 10 in the output are local, wide and sparse IDs respectively.

## Per-key metadata on Linux

[Native x86-64 measurements](https://github.com/armancharan/bcache/actions/runs/53239390496)
on an AMD EPYC 9V74, Ubuntu 24.04 GitHub runner. Five shuffled
blocks per case. Base is 72cddb2, B is fabbbfe and R is Redis 8.12.2
with jemalloc 5.3.0. Each row compares the same contents and seed over
loopback TCP. As above, one traffic connection, depth 64, 262,144 timed
commands, four reads per update, complete readback. Each collection has
eight elements, with 98,304 keys per case. Counts on other rows are keys.

The first three numbers are median total RSS in MiB after loading. The
first percentage is the difference between B and R. Rates are millions
of commands per second. Batch p99 is in microseconds. The last two
columns compare B with base using unrounded medians.

```text
Case             Base     B     R  vs Redis   B/R rate  B/R p99   Δrate   Δp99
counter/131072  14.21 13.45 15.05  -10.6%  0.86/0.79   93/107   +5.6%  -4.9%
counter/196608  18.03 16.50 19.36  -14.8%  0.77/0.81  110/101   -2.0%  +5.5%
counter/393216  28.76 25.44 30.55  -16.7%  0.74/0.78  106/109   -0.3%  +0.1%
counter/524288  35.19 31.41 35.75  -12.2%  0.71/0.64  111/163   +0.2%  +0.0%
hash/8          36.75 36.34 38.55   -5.7%  0.52/0.59  143/134   -1.9%  +0.8%
intset/8        18.02 17.73 15.61  +13.5%  0.57/0.67  139/117   -3.9%  -0.8%
list/8          29.38 29.54 28.42   +3.9%  0.55/0.62  142/126   +0.9%  +0.8%
set/8           23.92 23.53 22.46   +4.7%  0.54/0.61  147/134   +1.9%  -1.5%
str16/131072    15.52 15.09 17.53  -13.9%  0.86/0.76   92/112   +0.5%  +0.1%
str16/196608    19.33 18.64 23.20  -19.6%  0.81/0.79   98/101   -1.3%  -0.1%
str16/393216    31.19 29.75 37.79  -21.3%  0.74/0.75  106/119   -0.7%  +1.2%
str16/524288    39.79 37.85 45.93  -17.6%  0.72/0.61  108/166   +0.8%  -2.4%
zset/8          24.81 24.38 23.84   +2.3%  0.52/0.58  153/143   +3.1%  +0.7%
```

Packing both lengths for shared entries removes four bytes per row.
Dedicated entries take their length from the owning buffer. RSS also
depends on table capacity, allocator size classes and page residency.
The maxmemory charge remains an estimate. For 393,216 short strings,
raw names and values take 10.5 MiB. With the observed 7.27 MiB empty
RSS unchanged, half of Redis's loaded RSS would leave about 3.0 bytes
per key for all metadata and slack. This is a budget for this dataset,
not a universal lower bound.

An [earlier Xeon experiment](https://github.com/armancharan/bcache/actions/runs/53236474855)
compared the first packed-row build (d58b7a9) with a variant that
recomputed hashes on demand. For 393,216
short strings it saved another 7.1% of loaded RSS, at the cost of
19.7% more CPU per load command and 19.9% more per deletion relative
to B. For the same number of counters, it saved only 0.7% and raised
deletion CPU by 24.1%. The final build retains the cached hashes.

To reproduce the three main builds, use a disposable checkout at fabbbfe
and follow the setup above through compilation of the density client.

```sh
git restore --source=72cddb2 -- src tests
blood check .
blood --frozen build --release bcache.main -o base
git restore --source=fabbbfe -- src tests
blood check .
blood --frozen build --release bcache.main -o bcache
KEY_SWEEP=1 BLOCKS=5 SEED=6709 BUILDS="base bcache redis" python3 bench/linux/density.py
```

Each lifecycle line records seed, build, kind, keys, elements per key,
load elapsed and server CPU ns, then delete elapsed and server CPU ns.
After readback the client deletes all keys in a seeded permutation and
checks each reply and the final empty database. The reported loaded RSS
does not measure transient peaks or allocator retention after deletion.


### SET latency check

The first packed-row prototype increased plain SET batch p99 at depth
256 by 17.1% over the parent. A [21-block repeat](https://github.com/armancharan/bcache/actions/runs/53238400636)
on an AMD EPYC 7763 still showed +13.0%. The final version reuses the
already checked key length and compares the two lengths and type in
one check. The final comparison above uses another host, so compare
the two builds within each run.

The final run used 50 clients issuing 128-byte SETs over loopback TCP
to 65,536 keys, with identical traffic per block. Over 21 new blocks
at depth 256, the median plain rate was 7.499 vs 7.012 million/s for
base and 1.818 for Redis. Batch p99 was 2.50 vs 2.86 and 9.83 ms.
B improved throughput over base in 20 blocks and p99 in 17. With EX
3600 the rate improved 1.8% over base. Expiring batch p99 fell 0.9%
by separate medians but rose 2.6% by median paired change. At depth
one, throughput was 145k vs 144k and 133k/s. These results do not
establish a general reduction in tail latency.

The mixed cases have their own tradeoffs. Median throughput changed
−3.9% to +5.6% against base. Load CPU per command changed −3.0%
to +2.0%. Shuffled deletion CPU per key rose 15.2% for 393,216
counters (+5.9% by paired changes) and 12.9% for lists (+10.6%
paired). The reported memory savings do not imply cheaper deletes.

For the SET traces, use the three binaries above with the Linux
service driver. The run used blocks 26 through 46. The following
commands create a temporary copy of the driver with that seed offset.

```sh
clang-19 -O3 -Wall -Wextra -Werror -fPIC -shared bench/linux/service.c -o service.so
sed 's/in range(int(os.getenv("BLOCKS", "5")))/in range(26,26+int(os.getenv("BLOCKS", "5")))/' bench/linux/inprocess.py > bench/linux/repeat_rows.py
BLOCKS=21 MODES="base bcache redis" python3 bench/linux/repeat_rows.py
```
