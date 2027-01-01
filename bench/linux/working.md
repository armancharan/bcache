# Where the CPU time goes in a pipelined SET

## Overview

Keep the existing server. None of six variants produced a repeatable
gain across plain and expiring workloads. See the confirmation below.

On the Xeon 6975P-C, the timing shortcut won 55 of 56 paired throughput
comparisons across eight 50-client workloads. These cases share a runner.
The improvement is small compared with the gap to 10× Redis.

Median million SETs/s on the Xeon. Each client waits for all 256 replies
before submitting its next batch. The last two columns give timing-build
CPU nanoseconds per SET. The client and server run on separate cores.

| Active keys | Value bytes | Expiry | #60 | Timing | Redis | Server ns | Client ns |
|---:|---:|---|---:|---:|---:|---:|---:|
| 65,536 | 128 | None | 7.909 | 8.165 | 2.168 | 122.4 | 45.7 |
| 65,536 | 128 | EX 3600 | 7.181 | 7.363 | 1.594 | 135.6 | 49.6 |
| 65,536 | 8 | None | 9.212 | 9.440 | 2.527 | 105.8 | 24.4 |
| 65,536 | 8 | EX 3600 | 8.096 | 8.345 | 1.680 | 119.7 | 27.8 |
| 1,024 | 128 | None | 9.884 | 10.169 | 2.324 | 98.2 | 45.8 |
| 1,024 | 128 | EX 3600 | 9.027 | 9.343 | 1.686 | 107.0 | 49.5 |
| 1,024 | 8 | None | 11.349 | 11.645 | 2.591 | 85.7 | 24.4 |
| 1,024 | 8 | EX 3600 | 10.194 | 10.597 | 1.756 | 94.1 | 27.5 |

For 128-byte random plain SETs, 10× needs 21.68 million/s or about
46.1 ns per command on one core. The client alone used 45.7 ns on
its own core. Even the hot case still cost the server 98.2 ns. Reducing
lookup misses alone looks insufficient. The fastest relative result
in this table, 6.03×, is specific to hot expiring 8-byte values.

The same random plain case had 2.056 ms batch p99 versus 2.051 ms on
#60 and 7.801 ms on Redis. With expiry those numbers were 2.141,
2.292 and 10.197 ms. Total RSS was 19.34 vs 19.22 vs 24.46 MiB plain
and 19.88 vs 19.80 vs 26.90 MiB with expiry. No data structures grew.
The extra timestamp comparison lost all seven random 8-byte plain
pairs and all seven corresponding expiry pairs.

On EPYC 9V74 paired hashes won eight of nine full-range expiry pairs
but lost all five single-client expiry pairs at depth 256. They also
lost all five hot plain pairs. None of the four lookup variants won
more than five of nine full-range plain pairs. The ARM64 VM showed
a higher median for paired hashes on hot plain writes and a lower
one across the full range.

## Confirmation

Keep the #60 server. The [repeat](https://github.com/armancharan/bcache/actions/runs/53134141088)
on another Xeon 6975P-C runner gave timing 32 wins out of 56.
The median paired throughput change was between −0.5% and +0.8% in
each of the eight cases. The first result did not hold up. The repeat
built the [tested tree](https://github.com/armancharan/bcache/tree/d37f490ace4cc4e6c2297e3606c404a3ae999c3c)
with extra test coverage, omitted the seen variant and shuffled three
servers instead of four. The data cannot distinguish layout effects
from runner variation. The initial 55 wins came from one pair of
binaries on one host.

Median rates for 65,536 active keys, 128-byte values, in millions/s.
The last two columns compare #60 against Redis.

| Run | Case | #60 | Timing | Redis | #60 / Redis | RSS MiB #60 / Redis |
|---|---|---:|---:|---:|---:|---:|
| Xeon repeat | Plain | 8.124 | 8.214 | 2.227 | 3.65× | 19.29 / 24.46 |
| Xeon repeat | EX 3600 | 7.362 | 7.394 | 1.616 | 4.56× | 19.87 / 27.00 |
| ARM repeat | Plain | 5.649 | 5.778 | 1.615 | 3.50× | 17.73 / 21.47 |
| ARM repeat | EX 3600 | 5.335 | 5.156 | 1.170 | 4.56× | 18.30 / 24.20 |

On the ARM VM timing trailed #60 for 128-byte expiry in both runs.
Its 8-byte expiry median fell from 6.997 to 5.647 million/s in the
first comparison, then rose from 6.515 to 6.539 in the repeat.
One first-run timing sample took 898 ms against a fastest 235 ms.
All samples are included.

On the Xeon repeat, single-client 128-byte expiry at depth 16 rounded
to 0.437 million/s for both builds against Redis at 0.357. The 50-client
redis-benchmark control at depth 256 reached 8.560 million/s on #60
and 8.525 with timing. At depth one #60 reached 162,218/s against
163,025/s for Redis. The deep pipeline ratios do not generalize to
individual requests.

## Problem

At 10× Redis throughput, a single busy server thread has at most
100 ns divided by the Redis rate in millions of commands/s per SET.
The [50-client test](service.md) already counted about one read and
one write per 256 commands. Inside the server each lookup still needs
a hash, a slot, a row and a key comparison before updating the value.
Each command also has timing and eviction bookkeeping.

## Solution

The [lookup experiment](https://github.com/armancharan/bcache/tree/5544f5ba3b455455b06b874ada0ffc92a9b48903)
tests four changes to `probe_rows` against #60 (`c796127`).

- **Lanes** computes two hashes before the corresponding slot reads.
- **Fold** compares the head and tail of each 8–16 byte key using
  XOR and OR before storing one difference word. This saves 256 bytes
  of temporary arrays per group. Both comparisons together cover the
  entire key. Mismatches still take the full search path.
- **Spot** gathers page numbers and offsets during length checks. It
  adds 256 bytes of temporary arrays in exchange for skipping a second
  visit to the row for its address.
- **Both** combines spot and fold. None adds per-key storage.

The [accounting experiment](https://github.com/armancharan/bcache/tree/1d938644fbe61836cf9694f2a79819f68803b155)
tests two changes to `overwrite_run` independently. **Seen** compares
the 16 ms eviction tick before storing it. **Timing** records sub-µs
samples directly. Both callers already exclude hot tracking and a zero
slow-log threshold. The minimum positive threshold is 1 µs. Every
command still gets its own clock reading and histogram treatment.

## Notes

Use the [fixed-quota protocol](service.md) with 50 loopback TCP clients,
depth 256, 16-byte keys, 1,638,400 SETs per sample and persistence off.
Blood 0.0.19 release builds, Clang 19 and Redis 8.12.2. Pin the client
and server main threads to separate cores. Each block shuffles servers.
Keep 65,536 keys resident even when restricting writes to the first
1,024. Changing the active range also changes repeat frequency and
collision behavior. This is a locality sensitivity test. It cannot
attribute a specific number of nanoseconds to DRAM.

[Quota data](working-quota.csv) include elapsed time, server main-thread
CPU from schedstat, complete-batch p99 and total RSS. The CPU and repeat runs
also measure client thread CPU across the C driver. Client and server
execute concurrently, so their costs should not be added. The CPU run
uses seven blocks per case. The lookup run uses nine for the full
range on x86-64, five for the hot range and five throughout the ARM64
Linux VM. Redis in the VM uses libc. Each server gets the same trace
within a case. All replies, command counts, final values and sampled
TTLs are checked. EX 3600 renews existing deadlines.

[Single-client controls](working-cache.csv) cover GET, SET and mixed
pipelines over five blocks. [redis-benchmark controls](working-clients.csv)
use 128-byte random SETs in the lookup and Xeon repeat runs. See the linked trees'
`.github/workflows/service.yml` for build commands and patches. See
[lookup logs](https://github.com/armancharan/bcache/actions/runs/53132706804)
and [CPU logs](https://github.com/armancharan/bcache/actions/runs/53132971409).
Use the service helpers built as in the workflows and a release binary
named `base` to compare with redis-server on PATH.

```sh
export PYTHONPATH=bench/local BLOCKS=7
for bytes in 128 8; do
  for keys in 65536 1024; do
    WORKING=$keys VALUE_BYTES=$bytes python3 bench/linux/service.py base
  done
done
```

CSV run labels are `x86` (EPYC lookup), `arm` (VM lookup), `cpu`
(initial Xeon accounting), `confirm` (Xeon repeat), `armtime`
(VM accounting, five blocks) and `armrepeat` (VM full-range repeat,
seven blocks). Both Xeon accounting runs used seven blocks. VM
accounting compared base, timing and Redis. In the VM single-client
control the prior and renew labels map to base and timing.
