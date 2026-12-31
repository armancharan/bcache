# Linux TCP trials

Both experiments use the standard TCP server. No shared mapping, client
library, CPU pinning, persistence or pipelining is used for timed commands.
Compare binaries within the same run. The benchmark runners can differ in
CPU model and load. [Recorded MGET blocks](mget.csv) include all samples.

## Independent GET and SET

[The first native run](https://github.com/armancharan/bcache/actions/runs/52957778959)
on an AMD EPYC 7763 compared the original reply schedule with immediate
writes for small replies. Both use epoll. The trial also contained the
MGET change below, which these commands never execute. One client thread
owns each connection and uses a distinct key, alternating reads and writes.
Nine randomized blocks of 65,536 operations at each client count verified
every response. Throughput is the median of block rates. The p99 column
pools samples across all blocks.

| Clients | Server | Thousand commands/s | p99 µs |
| ---: | --- | ---: | ---: |
| 64 | Redis 8.12.2 | 66.0 | 1,143 |
| 64 | bcache baseline | 67.7 | 1,518 |
| 64 | Immediate | 60.8 | 1,164 |
| 256 | Redis 8.12.2 | 65.9 | 4,297 |
| 256 | bcache baseline | 67.8 | 4,205 |
| 256 | Immediate | 62.1 | 4,741 |

Immediate writes cost 8–10% of throughput and increased p99 with 256
clients. The retained build keeps the original reply schedule.

## One multi-key command per TCP round trip

MGET offers independent memory accesses within the command. The candidate
reuses the existing GET probes to look up 32 keys at a time. It verifies
the argument offsets and lengths, then accounts for each lookup and emits
replies in order. Any remaining keys use the ordinary loop. Tables with
fewer than 1,024 entries or any key expiry stay on the ordinary path.
Temporary storage is bounded independently of the number of keys.

Each fresh process loads 262,144 twelve-byte keys and eight-byte values.
The client selects keys uniformly with replacement. Each of five blocks
randomizes server order, shares its trace across binaries, checks response
bytes and reports mean time per entire MGET. Every case warms up for 32
calls. The 32-key case measures 4,096 calls, larger cases 512 calls.
Boundary checks cover misses, duplicate keys, non-string values, embedded
zero bytes and uneven argument lengths. CPU time per key includes the
server's TCP work. Linux uses the main thread's schedstat counter.

The first native run measured 253.80 µs for the baseline, 157.66 µs for
the candidate and 239.85 µs for Redis on 1,024-key MGET. The hot 256-key
case moved from 61.34 to 63.65 µs, a regression. The separate Mac trial
on an M2 Pro measured 162.75, 135.33 and 296.30 µs on the large case.
The Mac adaptation used the existing process CPU counter and local binary
paths. Cross-platform CPU figures are not directly comparable.

## Retained change

[The isolated rerun](https://github.com/armancharan/bcache/actions/runs/52958665527)
on an AMD EPYC 9V74 tested the same server source as cbc6272 against
bdc05ec and Redis 8.12.2. Only the MGET lookup change remained. Lower
times are better. Times are medians across five blocks in microseconds.

| Keys per MGET | Active keys | Original mean | New mean | Redis mean | New p99 | Redis p99 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 32 | 262,144 | 36.00 | 30.60 | 33.60 | 45.00 | 49.83 |
| 256 | 262,144 | 99.94 | 57.79 | 69.15 | 78.05 | 95.96 |
| 1,024 | 262,144 | 277.97 | 133.92 | 199.96 | 155.56 | 223.57 |
| 256 | 256 | 38.12 | 39.10 | 59.97 | 55.70 | 76.79 |

All five large random blocks beat both controls. The hot case regressed
2.6% against the original, consistent with less memory latency to hide.
At 1,024 random keys the main thread spent 116 ns per key, down from
256 ns. The Redis measurement was 181 ns per key.

Independent mixed GET/SET throughput in thousands of commands/s was
92.7 for the retained build, 92.2 for the original and 90.6 for Redis at
64 clients. At 256 clients those figures were 90.0, 89.8 and 87.6.
Those commands do not enter the modified code. Their small variation
against the original is a control for run-to-run noise.

Both native runs passed readiness and response validation. On macOS the
compatibility suite passed 147 of 148 tests on the first attempt. The
client reported ENOBUFS sending a large RESP3 request. That case passed
on an isolated rerun. The macOS measurements used mac-lookup as baseline
and mac-mget as candidate, with the client adapted to read macOS process
CPU usage.

## Reproduce on Linux

Use Linux x86-64, Python 3.12, Git, Clang 19, Blood 0.0.19 and Redis
8.12.2 on PATH. Run from this repository with bdc05ec available. The
baseline is that revision's standard server. Only the Python launcher's
C helper needs the portability patch. Neither server uses that patch.
The client sends regular TCP requests from a temporary directory.

```sh
set -eu
export BLOOD_CC=clang-19
work=$(mktemp -d)
mkdir "$work/base" "$work/trial"
git archive bdc05ec | tar xf - -C "$work/base"
git archive cbc6272 | tar xf - -C "$work/trial"
(cd "$work/base" && blood check . && blood --frozen build --release bcache.main -o "$work/trial/base")
cd "$work/trial"
blood check .
blood --frozen build --release bcache.main -o bcache
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
clang-19 -O3 -Wall -Werror -shared -fPIC bench/linux/point.c -o point.so
clang-19 -O3 -Wall -Werror -pthread bench/linux/clients.c -o clients
python3 bench/linux/check_ready.py
for n in 64 256; do
    CLIENTS=$n ROUNDS=$((65536/n)) BLOCKS=9 MODES="0 base redis" python3 bench/linux/run.py > "mixed-$n"
    python3 bench/linux/run.py --summary < "mixed-$n"
done
PYTHONPATH=bench/local python3 bench/linux/mget.py
```

See [bulk TCP comparisons](bulk.md) for the follow-up on MSET, MGET and pipelines.
