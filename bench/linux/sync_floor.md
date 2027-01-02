# Measuring the cost of synchronous AOF writes on Linux

This is a local TCP benchmark of `appendfsync always`. One or 50 blocking
client threads each change 16 private hot keys in each pipeline. Values
are 64 bytes. Each client waits for all 16 replies before sending again.
One warmup pipeline per connection is excluded. We check replies, read back
one final key per writer, check DBSIZE and require WAITAOF to succeed.
RDB schedules and automatic AOF rewrites are off for both servers.

## What can be inferred

Each run measures time from the client through receipt of the whole
pipeline. Clock readings use CLOCK_MONOTONIC in both processes. The elapsed
time includes descheduling. This closed-loop workload does not include
queueing for an external arrival rate. A single device stall can affect
an entire group, so the unit of replication is a randomized block.

| Mode | Filesystem | Measurement |
| --- | --- | --- |
| plain | Host | Uninstrumented reference |
| disk | Host | Record start, syscall completion and return of each successful fdatasync |
| ram | tmpfs | Same probe, negligible sync cost |
| paced | tmpfs | Delay return until at least 250 µs from entry |
| stall | tmpfs | Same, with a minimum of 2,250 µs every 250th successful sync |

Only the host runs exercise persistent storage. The three tmpfs controls
are volatile. No mode skips the syscall or converts an error to success.
Synthetic deadlines use absolute sleeps. Look at measured barrier durations
because the OS can wake a thread late. The stall counter starts at server
launch, including warmup. Each server forms its own groups, so stall
positions and numbers of affected requests can differ.

The ram result estimates the low-storage-cost floor under these CPU,
network and concurrency conditions. It still pays file writes and real
syscalls. Changing filesystems changes allocations and scheduling too.
A durable deployment needs measurements on its actual volume. These tests
do not establish a universal lower bound or prove survival of power loss.

## Reproduction

Use a disposable Linux checkout. Build the release binary with Blood
0.0.19 and have Redis 8.12.2 on PATH. The shared harness loads its existing
native helper even for TCP. The first patch command prepares that helper in
a fresh checkout. Allow at least 400 MiB available on /dev/shm and the host
test filesystem for 4,096 exchanges at 50 clients, plus client memory.
The default 500 exchanges fit an otherwise empty 64 MiB /dev/shm.
Keep assertions enabled.

```sh
set -eu
export BLOOD_CC=clang-19 CC=clang-19
blood check .
blood --frozen build --release bcache.main -o bcache
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
clang-19 -O2 -Wall -Werror -pthread -DSYNC_FLOOR bench/linux/clients.c -o floor-clients
clang-19 -O2 -Wall -Werror -shared -fPIC bench/linux/sync_floor.c -o floor.so
export BCACHE="$PWD/bcache" REDIS_SERVER="$(command -v redis-server)"
export PYTHONPATH=bench/local
export FLOOR_DISK=/tmp
df -hT "$FLOOR_DISK" /dev/shm
python3 bench/linux/power_cut.py
N=4096 BLOCKS=9 CLIENTS="50 1" python3 bench/linux/sync_floor.py > floor.log
python3 bench/linux/sync_floor_report.py < floor.log > floor.csv
```

Use FLOOR_DISK to select the real volume. A non-tmpfs mount alone does
not establish persistence. Test folders are private and temporary. Keep
the preload library restricted to these isolated benchmark servers.

## Reading the CSV

Each row describes one timed run. Percentiles select the zero-based
sorted index floor((samples − 1) × quantile). SET/s uses the earliest
client start and latest finish. Times are in microseconds per pipeline
or per sync as indicated. The summary on stderr uses medians across
blocks, then the range of block p99.9 values and paired p99.9 wins.

- `raw_p999_us` measures just the successful syscall. `barrier_*` includes
  the artificial delay, if any. `barriers_ge_2ms` counts long barriers.
- `pipelines_per_sync` divides timed exchanges by syncs in the timed
  interval. Timing excludes startup, warmup and final checks.
- `outside_p999_us` subtracts the intersection with all recorded sync
  intervals separately from each exchange **before** taking the percentile.
  A request may overlap another group's sync. This is elapsed time outside
  barriers, not the CPU time or a prediction of latency with a faster disk.
- `tail_overlap_pct` is the mean percentage of elapsed time overlapping
  syncs among exchanges at or above that run's p99.9. It measures overlap,
  not causal attribution. The controlled runs test sensitivity to delays.
- The uninstrumented row has no sync measurements. Compare plain and disk
  before relying on trace-derived quantities. Do not subtract their p99.9s
  to infer a probe cost.

## Results

[Linux x86-64 run](https://github.com/armancharan/bcache/actions/runs/53280567512)
on a shared AMD EPYC 9V45 runner, ext4 and tmpfs, Blood 0.0.19 release
build of the e797227 server with the benchmark at 3050959, Redis 8.12.2
with jemalloc. Nine blocks, 4,096 timed pipelines per client per mode.
[Raw block results](sync-floor-x86.csv) include all runs.

Median block p99.9 in milliseconds, 16 SETs per pipeline.

| Mode | bcache 1 client | Redis 1 client | bcache 50 clients | Redis 50 clients |
| --- | ---: | ---: | ---: | ---: |
| plain | 0.410 | 0.425 | 2.913 | 2.886 |
| disk | 0.454 | 0.426 | 1.476 | 2.848 |
| ram | 0.065 | 0.070 | 0.791 | 2.111 |
| paced | 0.382 | 0.403 | 1.212 | 2.748 |
| stall | 2.348 | 2.354 | 2.988 | 3.383 |

**Storage varied during the run.** With 50 clients the first four traced
blocks recorded maximum barriers of 17.78–20.75 ms across the two servers.
In those blocks 94–97% of the slowest exchanges' elapsed time overlapped
barriers. The final five traced blocks had maxima of 0.54–1.39 ms.
The uninstrumented results changed at about the same time. We have no
evidence identifying why the host changed. These are descriptive ranges
chosen after observing the data.

| 50 clients, plain p99.9 | bcache | Redis |
| --- | ---: | ---: |
| First four blocks | 12.39–17.64 ms | 15.91–19.06 ms |
| Final five blocks | 1.27–2.91 ms | 2.78–2.89 ms |

At 50 clients bcache had lower uninstrumented p99.9 in eight of nine paired
blocks. Its median across blocks was slightly higher. With the two clusters
of measurements, this median depends heavily on the middle run. Median
throughput was 793,070 versus 560,586 SET/s. No general disk-tail advantage
can be inferred from this runner.

The paced control measured a median barrier around 309 µs for both
servers at 50 clients. The stall control raised bcache p99.9 from 1.212 to
2.988 ms while p50 barely changed (974 to 975 µs). The measured tmpfs
floor for bcache ranged from 0.745 to 0.891 ms across all nine blocks.
These controls help separate host stalls from server and client costs.

[ARM64 Docker cross-check](sync-floor-arm.csv) used nine blocks per case,
4,096 exchanges for one client and 500 for 50 clients due to the 64 MiB
tmpfs limit. At 50 clients bcache and Redis measured 0.738 and 1.981 ms
on tmpfs and 5.152 and 5.290 ms uninstrumented on the container filesystem.
A 500-exchange block has few independent tail events. Do not pool the two
architectures or compare their absolute disk speed as a CPU effect.
