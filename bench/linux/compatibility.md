# Linux compatibility and TCP regression checks

## Overview

On Linux, e5b1109 restored acknowledged writes after SIGINT and SIGTERM
with saving enabled. It matched Redis 8.12.2 on the decimal probes.
Against b8e9384, median TCP throughput changed by less than 0.4% on each
host. Individual workloads moved more. Linux release qualification remains open.

## Problem

Linux skipped shutdown signal registration. A signal could terminate
the server before it saved the dataset. Separately, using binary64 for
increments lost precision on systems where Redis uses wider arithmetic.
For example, adding −0.1 to a missing string returned −0.10000000000000001
on the old ARM64 build. This also interrupted comparisons that mix many
unrelated commands. Five integration tests could not link against Darwin
process APIs.

## Solution

* Feed SIGINT and SIGTERM through one nonblocking signalfd, watched by
  epoll or the poll fallback. The ordinary shutdown code owns persistence
  and follower coordination. The server needs one additional descriptor
  and fails startup if signal registration fails.
* Use native long double through decimal increments, array aggregates
  and blocking timeout conversion. Ordinary decimal replies start with
  64 bytes of scratch space and can grow to 5,120 bytes. Precision varies
  by platform. Linux OBJECT ENCODING uses the observed 41-byte combined
  key and value threshold for eligible strings. Storage is unchanged.
* Measure Linux process CPU with a process clock and memory via
  smaps_rollup. The footprint fixture measures anonymous memory plus swap.
  All TCP comparisons use total resident memory, including file-backed pages.

### Like-for-like TCP measurements

[All 540 observations](compatibility.csv) · [Native x86-64 run](https://github.com/armancharan/bcache/actions/runs/53099173037)

The table gives the median of 18 workload ratios. Each ratio divides the
candidate median by the reference median over five interleaved blocks.
Higher throughput helps. Lower resident memory and batch p99 help.

| Host | Reference | Throughput | RSS | Batch p99 |
|---|---|---:|---:|---:|
| Xeon 6975P-C | b8e9384 | 1.0031× | 0.9992× | 0.9961× |
| ARM64 VM | b8e9384 | 0.9999× | 0.9879× | 1.0064× |
| Xeon 6975P-C | Redis | 1.0824× | 0.8335× | 0.9400× |
| ARM64 VM | Redis | 1.0962× | 0.8578× | 0.9133× |

Compared with the previous build, the largest median throughput decline
was 1.8% on ARM64 for individual 8-byte GETs. The largest batch p99
increase was 7.6% on ARM64 for 8-byte GETs at depth 16. On x86-64
expiring SETs at depth 256 lost 1.5% throughput and p99 rose 4.4%.
Five blocks cannot distinguish small changes reliably.

Compared with Redis, bcache had higher median throughput and lower RSS
in 18 of 18 cases on x86-64 and 16 of 18 on ARM64. On ARM64 individual
GETs and SETs with expiry trailed by 2.4% and 1.0%. Eleven cases on
both hosts passed the stricter test of at least 5% more throughput,
lower RSS, no higher p99 and four paired throughput and RSS wins.
Three depth-256 SET cases exceeded 2× on both hosts. None reached 10×.

## Notes

Each server uses one loopback TCP connection for timed commands, without
persistence, TLS or shared memory. Client and server run on separate
logical CPUs. The same seed generates 65,536 keys with binary values of
8 or 128 bytes, plus a 128-byte case with one-hour expiry. Workloads
cover GET and SET at depths 1 and 16, seven GETs per SET at depth 16,
and SET at depth 256. The client checks replies, reads back every key
on a second connection and samples TTLs. These tests measure ordinary
cache traffic. They do not measure decimal throughput or shutdown time.

Build b8e9384 as ./base and e5b1109 as ./bcache using Blood 0.0.19,
Clang 19 and the frozen release build. Use Redis 8.12.2 on PATH.
Run in a disposable checkout. The client patch applies only to the driver.

```sh
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
clang-19 -O3 -Wall -Werror -shared -fPIC bench/linux/overlap.c -o overlap.so
export PYTHONPATH=bench/local BIN=./bcache
for check in decimal shutdown renew pipeline_set bulk overlap ready
do
    python3 "bench/linux/check_$check.py" || exit 1
done
CACHE_TRIAL=compat BLOCKS=5 python3 bench/linux/cache_mix.py
python3 bench/linux/cache_report.py bench/linux/compatibility.csv compat prior
python3 bench/linux/cache_report.py bench/linux/compatibility.csv compat redis
```

### Full Linux run

[Case ledger](compatibility-tests.csv) · [Earlier run](qualification.md)

| ARM64 Linux run | Selected | Passed | Failed | Could not link |
|---|---:|---:|---:|---:|
| b8e9384, previous unresolved cases | 77 | 18 | 54 | 5 |
| e5b1109, same cases within the full run | 77 | 70 | 7 | 0 |
| e5b1109, whole suite | 1,349 | 1,340 | 9 | 0 |

Both builds ran as an unprivileged user in a loopback-only Debian
container with IPv6 enabled, privileged ports below 1024, lsof, OpenBSD
netcat and absolute binary paths. The 18 cases already passing under those
conditions are excluded from the 52 additional recoveries. Those 52 include
server fixes, fixture corrections, link repairs and timing variation. One
LATENCY test failed in a focused run and passed in the full run.

Two additional TLS failures came from a missing system CA bundle in this
container. Both passed in a focused rerun after installing the Debian
bundle. The full-run counts above preserve the original outcome. The seven
other failures covered binary glob ranges, two configuration comparisons,
memory pressure with a half-closed client, config-file parsing, scoped IPv6
and the wording and output streams of system diagnostics.

Use an isolated environment with the above tools and ca-certificates.
With the server and Redis CLI built, run from the project root. The longer
per-test allowance covers tests that intentionally wait a minute.

```sh
export BCACHE="$PWD/bcache" REDIS_SERVER="$(command -v redis-server)"
BLOOD_NO_VERDICT_CACHE=1 blood test --timeout 180 --slowest 12
```

### Follow-up with the CA bundle installed

The [half-close change](half-close.md) and the Linux socket-mode change
brought the original 77 cases to **72 passing** on be37d57. A second
uncached ARM64 run executed all 1,349 tests. **1,342 passed and seven
failed**, with no skips or link refusals. The ledger above includes both
full runs and the two additional failures. There were no changes to the
test assertions between those runs.

* Five failures repeated. These cover high-byte glob ranges, two CONFIG
  comparisons including OOM score settings, a scoped IPv6 fixture that
  expects a macOS loopback interface and link-local address, and the
  Linux system diagnostic output. The container has ::1 on lo.
* The second full run also saw a vector-search interruption during
  REPLICAOF and a missing append-only base manifest after loading.
  Both passed in two isolated reruns each on be37d57 and e5b1109.
  Those retries leave the full-run failures unresolved.
* On Linux a quoted empty unixsocketperm means zero, leaving permissions
  to the process umask. A missing argument remains an error. With umask
  027 the empty and zero cases both created mode 0750 sockets. The
  explicit modes 0600 and 0770 matched Redis on disk and in CONFIG GET.
  Use an explicit mode to avoid relying on the inherited mask. To repeat,
  run `PYTHONPATH=bench/local python3 bench/linux/check_socket_mode.py`.
* With idle TCP clients, the main threads of e5b1109 and
  be37d57 showed no measurable runtime increase in /proc/PID/schedstat
  over ten seconds on the ARM VM. Both answered PING afterward.
  This is one idle sample, with no scheduled persistence or replication.

### Final TCP comparison on be37d57

[Primary samples](compatibility-final.csv) · [ARM repeat](compatibility-confirmation.csv) ·
[Same-binary control](compatibility-sham.csv) · [Native AMD EPYC 7763 run](https://github.com/armancharan/bcache/actions/runs/53106264250)

Same workloads and five-block procedure as above. Ratios give the median
across the 18 case medians. The control used be37d57 for both bcache
labels, with Redis still present. A ratio of 1.000 would mean no difference.

| Host | Reference | Throughput | RSS | Batch p99 |
|---|---|---:|---:|---:|
| EPYC | b8e9384 | 0.986× | 0.996× | 1.021× |
| EPYC | Same binary | 0.996× | 1.007× | 1.005× |
| EPYC | Redis | 1.153× | 0.825× | 0.923× |
| ARM VM | b8e9384 | 0.989× | 0.988× | 1.287× |
| ARM VM repeat | b8e9384 | 1.094× | 0.989× | 0.939× |
| ARM VM | Same binary | 1.101× | 1.000× | 0.864× |
| ARM VM | Redis | 1.082× | 0.858× | 0.903× |
| ARM VM repeat | Redis | 1.064× | 0.858× | 0.688× |

On x86-64 all 18 cases had higher median throughput and lower RSS than
Redis. Three reached 2×. On the ARM VM the joint count was 13 and then
11. The same-binary control showed large differences there. Small timing
changes on that VM remain inconclusive.

**Regression to investigate.** On EPYC, expiring 128-byte SETs at depth
256 fell from 2.883 to 2.529 million commands/s, losing all five paired
blocks. Batch p99 rose from 118 to 128 µs. Redis reached 0.796 million/s.
A 3.18× lead over Redis still leaves a 12.3% decline against b8e9384.
The same-binary control for this case differed by 3.5%. This deserves
a dedicated repeat with intermediate revisions on a stable host. The
largest x86 p99 increase was 17.8% for 8-byte SETs at depth 16.

To reproduce, use b8e9384 and be37d57 in the commands above. For the
control, supply the same be37d57 executable as both ./base and ./bcache.
Use the corresponding CSV filename with cache_report.py.

[Follow-up with two x86 CPUs, expiry checks and plain SET controls](renewal-cost.md).
