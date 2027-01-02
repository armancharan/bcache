# Mixed TCP requests during synchronous AOF commits

This Linux benchmark measures GET and SET separately. It tests whether slow
requests coincide with long syncs and whether the effect changes on different
filesystems. The caller supplies a writable scratch directory. No part of the
harness formats or remounts storage.

## Run

Use a disposable Linux checkout with the project compiler, Clang, Python 3,
the [Linux client library](sync_floor.md) and Redis. Build the reference
server as `./base` and the candidate as `./bcache` in the repository root.
The initial comparison used 8681385 and 21a4fa0 respectively, with release
builds from Blood 0.0.19 and Redis 8.12.2. Run the following in Bash from
the repository root with `SCRATCH` set to a directory on the volume to test.

```sh
set -euo pipefail
export REDIS_SERVER="$(command -v redis-server)"
export PYTHONPATH=bench/local
clang -O2 -Wall -Werror -pthread bench/linux/mixed_sync.c -o disk-client
clang -O2 -Wall -Werror -shared -fPIC bench/linux/sync_floor.c -o floor.so
findmnt -T "${SCRATCH:?}" -o SOURCE,FSTYPE,OPTIONS
for block in {0..6}; do
    python3 bench/linux/mixed_sync.py "$SCRATCH" native "$block"
done >mixed.log
python3 bench/linux/mixed_sync_report.py <mixed.log >mixed.csv 2>summary.txt
```

Each invocation starts 12 servers sequentially in fresh subdirectories.
The preloaded [probe](sync_floor.c) records real fdatasync calls in a
separate shared-memory trace. Synthetic delays are disabled. Keep assertions
enabled. The trace holds 65,536 syncs and the client holds up to 500,000
requests per connection. The benchmark fails if either limit is exceeded.

## Reading the results

Each three-second run has 50 loopback TCP connections with one outstanding
command per connection. Each writer changes one 64-byte value on a private
12-byte key. With 10 writers the 40 readers either follow those keys
(`shared=1`) or read independent keys. With 25 writers the other 25 read
independent keys. Servers use appendfsync always with automatic AOF rewrites
and scheduled snapshots disabled. Clients check framing, nondecreasing
versions on shared keys, unchanged independent values, final writer values
and WAITAOF before and after load.

The report compares the target, Redis and a second run of the identical
base executable (`copy`) with the first base run in each shuffled block.
Use the duplicate to gauge noise. Compare paired changes within the same
mode. A median of paired changes can differ from a ratio of medians.
An exchange starts just before send and ends after the full reply. Rates
use the interval from the first send through the last reply, including
requests that crossed the cutoff. This closed-loop load does not measure
queueing at a fixed arrival rate.

The tail starts at sorted index floor((N − 1) × 0.999) for each operation.
`tail_sync_fraction` divides the summed overlap of those requests with
recorded sync intervals by their summed duration. Concurrent requests can
all include the same stall. This measures coincidence, including time when
the syncing thread was descheduled. It cannot establish device service time
or prove that each read waited for the sync. The sync distribution covers
the whole run and is repeated on the GET and SET rows.

The mode argument is a label. For storage comparisons run the same numbered
blocks against each volume, rotate volume order and record the actual mount
options. The original experiment used `native` for host ext4, `private` for
a separate ext4 journal on a preallocated loop image, and `immediate` for
that same image mounted with max_batch_time=0. The latter two share the
backing device. A private journal cannot isolate physical I/O, and a loop
device adds another layer. Keep write barriers enabled. A sync benchmark
cannot establish power-loss safety.
