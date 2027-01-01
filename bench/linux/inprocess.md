# In-process execution of pipelined SET on Linux

## Overview

Keep the existing server. Removing internal TCP made direct page
writes possible but both threaded builds lost all seven paired blocks
against bcache for each pipelined workload. The inline trial won four
plain blocks and one expiry block. No layout reached 10× Redis.

[Native Linux run](https://github.com/armancharan/bcache/actions/runs/53144539846)
on a shared Xeon 6975P-C, seven shuffled blocks. Every server could
use CPUs 0 and 1 on separate physical cores, client on CPU 3 sharing
a core. Medians in millions of SETs/s, ms per pipeline, ns of server
CPU per SET and MiB PSS. EX means EX 3600.

| Depth 256 | Plain | p99 | CPU | PSS | EX | p99 | CPU | PSS |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Redis | 2.267 | 7.32 | 441 | 22.08 | 1.589 | 10.64 | 629 | 24.54 |
| bcache | 7.004 | 2.29 | 143 | 16.97 | 7.320 | 2.16 | 137 | 17.56 |
| inline | 7.428 | 2.07 | 135 | 17.38 | 6.798 | 2.55 | 146 | 17.97 |
| probes | 4.683 | 3.72 | 286 | 17.80 | 4.302 | 3.71 | 310 | 18.34 |
| pages | 4.323 | 3.98 | 325 | 17.73 | 3.824 | 3.88 | 366 | 18.34 |

Depth-one plain SET reached 231k/s for Redis, 250k/s for bcache,
249k/s inline, 244k/s probes and 246k/s pages. Individual requests
cannot trigger the group path. Pipeline gains do not generalize here.

At 10× plain Redis the endpoint would have to sustain 22.67M/s,
or 44.1 ns between completions on average. Even with perfect overlap
two cores could spend only 88.2 CPU ns per SET. The existing server
used 143 ns. The pages build spent 207 ns on the leader alone plus
about 118 ns on helpers. The client used 51 ns per SET against bcache,
so a future claim near 10× also needs a multi-threaded client check.
The data argue against another split of the same work at this size.

ARM64 Linux VM medians in millions/s. The client ran on CPU 9 and
servers on contiguous CPUs starting at 0. One CPU runs the task API
inline. Host speed varied substantially between trials. An apparent
one-CPU win for pages failed to reproduce. Compare within each row.

| CSV host | CPUs | Blocks | Plain bcache / probes / pages | EX bcache / probes / pages |
|---|---:|---:|---:|---:|
| arm | 2 | 5 | 6.65 / 4.17 / 3.60 | 6.95 / 3.79 / 3.19 |
| arm4 | 4 | 3 | 6.12 / 2.71 / 2.53 | 7.00 / 2.55 / 2.21 |
| arm1 | 1 | 3 | 6.81 / 7.37 / 8.43 | 7.06 / 6.99 / 7.30 |
| again | 1 | 7 | 5.03 / 5.28 / 4.26 | 4.03 / 3.49 / 3.34 |

## Problem

The [TCP router](endpoint.md) copied and re-parsed commands, then
waited for internal replies. Could two CPUs execute directly against
one bcache table cheaply enough to reach ten times Redis throughput?
A faster internal loop only counts if clients see the gain through
the public TCP socket.

## Solution

The [experimental patch](inprocess.patch) uses the existing dispatcher,
hash table, page allocator and TCP server. Each run uses one process
and one listening socket. There is no additional transport. The
alternative builds isolate where the synchronization happens.

- **bcache** is the unpatched server.
- **inline** uses the new 128-command lookup and validation pass with
  Blood's deterministic layer, which runs inline on native builds.
  The event loop writes the values.
- **probes** lets the Blood pool look up and validate four chunks of
  32 commands. The event loop waits for the tasks and writes the values.
- **pages** also splits the backing pages into two disjoint ranges.
  Each task scans the descriptors in wire order and copies only the
  values destined for its range. The event loop waits again before
  updating metadata, accounting and replies.

The first frame sets the layout. Workers check every other byte
outside the binary key and value, including EX/PX arguments. The
entire group must be present, have reply space and qualify for
in-place overwrites. A miss, resize, expired key, changed option or
intervening command returns control to the existing paths before any
speculative write. No table growth or row relocation is allowed during
the group. The original eligibility checks exclude transactions,
watches and other modes that require side effects.

All occurrences of a key use the same page until both phases finish.
A conflicting write cannot overtake an earlier one. No other client
or read can run between the stores and the metadata updates. Ordinary
pipelines do not promise transaction isolation. MSET, MGET and EXEC
remain on the original serialized path. This concerns visibility in a
live process. We did not test durability, process failure, background
fork interactions or the full compatibility suite. Group work can be
charged to the first SET in per-command timing statistics.

## Notes

[Raw trials](inprocess.csv) use the [same client and trace](endpoint.py)
for every build including Redis 8.12.2. Blood 0.0.19 release builds use
Clang 19. Persistence is disabled. One pinned client thread drives 50
persistent loopback TCP connections with one outstanding batch each.
Each fresh process gets 65,536 preloaded 16-byte keys. Clients have
disjoint key sets and independently overwrite random keys with
128-byte binary values. Each depth-256 trial issues 1,638,400 SETs
using 16 batches per client repeated eight times. Depth one issues
25,600 SETs using 256 requests per client repeated twice. The harness
shuffles layouts and workloads within each block and reuses the same
trace across builds. The client verifies replies, aggregate SET counts,
DBSIZE, every final value and sampled TTLs. The timed traces measure
warm overwrites. Concurrent conflicting accesses are correctness tests.

CPU is Linux process CPU time across all threads, including helper
threads. The leader's schedstat is a separate diagnostic with slightly
different sampling boundaries. PSS is proportional resident memory
sampled after timing. The p99 column is the median of each trial's 99th
percentile time to finish one whole batch. Ratios divide median rates.
Small changes can reflect placement, the client or host noise.

### Reproduce

Run in a clean disposable checkout on Linux with Redis on PATH.
The following commands modify the checkout to build each variant.
Use a separate checkout for production work.

```sh
set -eu
export CC=clang-19 BLOOD_CC=clang-19 BCACHE="$PWD/bcache" PYTHONPATH=bench/local
blood check .
blood --frozen build --release bcache.main -o bcache
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
clang-19 -O3 -Wall -Werror -shared -fPIC bench/linux/overlap.c -o overlap.so
clang-19 -O3 -Wall -Wextra -Werror -fPIC -shared bench/linux/service.c -o service.so
cp bcache base
git apply bench/linux/inprocess.patch
build() {
  blood check .
  blood --frozen build --release bcache.main -o "$1"
}
build pages
sed -i 's/STORE_PARALLEL: bool = true/STORE_PARALLEL: bool = false/' src/server/dispatch.blood
build probes
sed -i 's/std.tasks.PoolTasks/std.tasks.Tasks.Deterministic/' src/server/main.blood
build inline
for candidate in pages probes inline; do
  export BIN=./$candidate
  python3 bench/linux/check_inprocess.py
  python3 bench/linux/check_pipeline_set.py
  python3 bench/linux/check_renew.py
done
BLOCKS=7 python3 bench/linux/inprocess.py
```

The ARM64 VM used five blocks. Its additional four-CPU check used
`WIDTH=4 MODES="bcache redis probes pages" BLOCKS=3 python3 bench/linux/inprocess.py`.
Repeat that command with WIDTH=1 for arm1. For again use WIDTH=1
and BLOCKS=7 with the default five builds.

### ARM64 diagnostics

In a separate ordering control we reversed only the iteration through
the descriptors inside each page task. The [boundary test](check_inprocess.py)
failed on its pipelined replies. It passed on the unmodified candidates.
This also confirms the test reached the parallel store path.

A short idle check after 128 deep overwrites of 256 keys per batch
recorded no increase in process CPU time over three seconds for either
pooled build, with three threads visible per process. Sampling followed
a 200 ms settling interval. This does not measure the initial wake-up
cost or establish a long-run idle bound.

For a scheduling control we used the same task API on 128 integers.
Each chunk increments just one counter. The two calls together cost
12.8 ns per nominal command at width two and 36.9 ns at width four
(median of eight pairs of 20,000 iterations divided by 128 commands).
Compare that with 127 ns of extra wall time per plain SET at width two
from the real server medians. Tiny tasks can finish on a single thread
before a sibling runs. Their time alone cannot explain the regression.
Extra descriptor passes, contention, data movement between cores and
waiting for the slower task are plausible contributors. The test
cannot apportion them.

To reproduce the scheduling control in an empty directory, save the
following as `handoff.blood`.

```blood
namespace handoff

// Time the same task shapes without the table, client or TCP.
priv fn sample(chunk: u64) -> u64 needs { std.tasks.Tasks } {
    let data=[0u64;128]
    let start=std.perf.now_ns()
    for i in 0..20000 {
        std.tasks.par_for_chunks_mut<u64>(mut data,chunk,|group: u64, mut part: [u64]| {
            part[0]+=1
        })
    }
    let elapsed=std.perf.now_ns()-start
    for j in 0..128/chunk { assert data[j*chunk] == 20000 }
    elapsed
}

pub fn main() -> u8 needs { std.os.Libc } {
    provide { std.tasks.PoolTasks } {
        try {
            for i in 0..8 {
                let chunk=if i%2 == 0 { 32u64 } else { 64u64 }
                let first=sample(chunk)
                let second=sample(96-chunk)
                std.os.print("$i $chunk $first $second\n")?
            }
            0
        } catch { _ => 1 }
    }
}
```

```sh
echo 'Package { name: "handoff", src: ".", entry: "handoff.main", ffi: Ffi { symbols: [] } }' > package.blood
echo 'Workspace { members: ["."] }' > workspace.blood
blood check .
blood --frozen build --release handoff.main -o handoff
for mask in 0 0,1 0,1,2,3; do taskset -c "$mask" ./handoff; done
```

Each row gives the iteration, first chunk size, then elapsed ns for
the first and second loops. Chunk sizes alternate between 32 and 64.
