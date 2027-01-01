# Linux TCP latency and CPU attribution

Use a private loopback sandbox with at least three allowed CPUs, Python 3,
taskset, a C compiler and Redis on PATH. Build the release binary as usual.
Keep a copy of the pre-epoll server from commit a82b753 as ./poll. Run from
the repository root with assertions enabled and at least 5,000 open files
available per process.

```sh
clang -O3 -Wall -Werror bench/linux/probe.c -o probe
python3 bench/linux/check_ready.py
export SERVERS="./poll ./bcache redis-server"
BLOCKS=3 COUNT=6000 IDLE="0 128 1024 4096" python3 bench/linux/attribute.py
SERVERS="./bcache redis-server" BLOCKS=4 IDLE=128 LOAD="quiet local" python3 bench/linux/attribute.py
SERVERS=./bcache IDLE=128 LOAD="quiet server client other" python3 bench/linux/attribute.py
SERVERS="./poll ./bcache" BLOCKS=3 COUNT=90000 IDLE=128 LOAD=burst python3 bench/linux/attribute.py
```

Each randomized case starts a new server without persistence, verifies one
PING on each quiet socket, and validates every GET on a separate depth-one
connection. One setup connection stays open. The first 500 GETs warm the
connection. Results are JSON lines with times in nanoseconds. Compare medians
of per-run statistics. Use the epoll field to check that the process held
an eventpoll descriptor before and after the test.

The default uses separate guest CPUs for server and probe. The local case
pins both to the same CPU. The server, client and other cases add a busy
loop on the indicated CPU for the duration of the trial. These are diagnostic
controls only. The burst case fills bcache's slots and verifies 320 refusals
per wave over four waves. It requires bcache's BC_CLIENTS setting.
Arrival, between and expiry cover GETs completing 0–50, 50–380 and 380–450 ms
after each wave begins. Each array gives the sample count, p99, p99.9 and
the portion of the p99.9 sample before the kernel receive timestamp.
These windows can include unrelated work.

## Interpretation

- cpu and sched_wait use the server main thread's /proc schedstat deltas per
  request including warmup, with some startup and teardown overhead. Runnable
  wait excludes time sleeping in poll or epoll and does not establish host
  scheduling delay inside a VM.
- tail_* fields average the slowest 0.1% of GETs. tail_pre spans client send
  through the Linux receive timestamp on the reply, including server work.
  tail_post spans receipt through recvmsg return, including client wake-up,
  scheduling and copy time. Neither measures pure kernel execution.
  tail_send and tail_cpu overlap those intervals.
- End-to-end timing uses CLOCK_MONOTONIC. SO_TIMESTAMPNS uses CLOCK_REALTIME.
  An inconsistent interval increments invalid_timestamps. Its latency remains
  in the distribution and any affected tail split is reported as null.

## Loopback measurements on LinuxKit

ARM64 LinuxKit 6.5.11 in Docker Desktop on an M2 Pro, ten guest CPUs,
Redis 8.12.2. Values below are medians across three randomized blocks
of 6,000 synchronous GETs each. Compare a82b753 (poll) with 08310b1
(epoll, TCP_NOTSENT_LOWAT and bounded expiry). Times in microseconds.

| Extra idle sockets | Server | p50 | p99 | p99.9 | Server CPU per GET |
| ---: | --- | ---: | ---: | ---: | ---: |
| 0 | poll | 36.08 | 56.38 | 106.50 | 14.43 |
| 0 | epoll | 36.96 | 53.75 | 102.08 | 14.44 |
| 0 | Redis | 37.92 | 57.83 | 79.21 | 15.63 |
| 1,024 | poll | 112.54 | 176.25 | 470.88 | 117.93 |
| 1,024 | epoll | 36.71 | 56.79 | 107.04 | 14.23 |
| 1,024 | Redis | 38.04 | 56.71 | 87.96 | 15.22 |
| 4,096 | poll | 601.50 | 1,448.33 | 2,009.33 | 651.08 |
| 4,096 | epoll | 36.67 | 53.21 | 99.50 | 14.36 |
| 4,096 | Redis | 37.33 | 58.00 | 109.42 | 14.86 |

At 4,096 quiet sockets, server runnable wait averaged under 0.05 µs per
request on both builds. CPU time grew with the poll set. Switching to
persistent readiness removes the scan and adds kernel registrations and
16 bytes of event storage per provisioned entry. The two paths still use
blocking waits. A separate epoll-only run (7ee9f48) measured 51.46 µs p99
at 4,096. The small tail sample makes exact p99.9 rankings unreliable.

Placement also matters. With 128 quiet sockets on 7ee9f48, moving the
probe onto the server CPU changed median latency from 35.96 to 6.38 µs
(Redis 36.71 to 7.25 µs, four blocks of 12,000). This changes several
costs together, including guest wake-ups and cache locality. It does
not isolate host scheduling or justify pinning production clients.

The burst comparison used four blocks of 90,000 GETs each on 7ee9f48
and 08310b1. Limiting expiry to four closes per turn and applying Linux
backpressure at 512 KiB of unsent data reduced expiry-window p99.9 from
235.50 to 88.56 µs. Arrival-window p99.9 rose from 155.69 to 163.10 µs.
Overall p99.9 moved from 97.79 to 92.33 µs. One invalid timestamp split
occurred on the final build. Expired clients may wait extra turns for
their refusal. Bulk transfers over high-latency networks remain untested.

For saturation, build bench/linux/clients.c as ./clients, copy ./poll to
./base and run the following from the build directory.

```sh
CLIENTS=256 ROUNDS=192 BLOCKS=5 MODES="base 0 redis" python3 bench/linux/run.py > mixed.jsonl
python3 bench/linux/run.py --summary < mixed.jsonl
```

| 256 active clients, depth one | Median kops/s | Pooled p99 µs | Pooled p99.9 µs |
| --- | ---: | ---: | ---: |
| poll | 104.1 | 3,002 | 3,487 |
| epoll | 103.9 | 3,014 | 3,536 |
| Redis | 101.5 | 3,252 | 5,378 |

Throughput was flat under saturation. An earlier nine-block epoll-only
trial also showed a higher pooled p99.9 than poll (3,204 vs 3,008 µs).
These VM results leave physical Linux hosts and real NICs unqualified.

## Separate ARM64 shared-memory trial

Use a disposable ARM64 Linux checkout and a trusted launcher. The patch
targets Linux only. It enables the 16-byte lock-free cell ABI, registers the
inherited wake pipe with epoll or poll and adapts the macOS benchmark client.
It uses the existing library filename for the Linux ELF build. Only the
main thread CPU field of usage() is populated. Use the existing restrictions
in [the local experiment](../local/README.md). Never share these descriptors
with an untrusted client. Direct reads bypass normal server read accounting.

```sh
git apply bench/linux/local-arm64.patch
blood --frozen build --release bcache.main -o cells
clang-19 -O3 -Wall -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
export BIN=./cells
python3 bench/local/check_handles.py
python3 bench/local/check_values.py
python3 bench/local/check_binary.py
BLOCKS=6 COUNT=65536 python3 bench/local/handles.py > handles.jsonl
python3 bench/local/handles.py report < handles.jsonl
BLOCKS=4 SIZES="64 256 512 1024 4096" python3 bench/local/values.py > values.jsonl
python3 bench/local/values.py report < values.jsonl
```

Same VM, 256 random pre-registered keys, eight-byte values, 16,384 resident
keys. Median block means in ns per iteration with prebuilt inputs, one
producer and TCP verification after each block. Inclusive adds registration
and session setup through final drain. These are amortized costs. They do
not establish individual request percentiles or a speedup over Redis TCP.

| Operation | Double log loop | Registered loop | Registered inclusive |
| --- | ---: | ---: | ---: |
| Warm GET | 52.69 | 20.44 | 31.28 |
| Cold start GET | 55.32 | 22.15 | 25.73 |
| SET | 120.46 | 25.39 | 29.41 |
| SET then verified GET | 151.89 | 45.53 | 49.73 |

Separate verified read loops averaged 34.72 ns at 64 bytes, 73.28 at 256,
116.89 at 512, 202.95 at 1,024 and 763.95 at 4,096 (median of four
blocks). The last two sizes used 128 and 32 keys respectively.

### Recovery after oversized TCP writes

The initial trial sometimes missed an eight-byte replacement after a
65,000-byte SET and GET. A split TCP frame caused global revocation before
the server had a command to execute. The server now checks an incomplete
standalone SET with the RESP parser, retaining the old image until commit.
It retires an unrepresentable value and publishes the next eligible SET.
This also applies above the 64 KiB pipeline classification limit. Unknown
suffixes still revoke the mirror. No additional persistent storage is
needed. Probing an incomplete SET can allocate temporary argument offsets.

Build c82d3dd and the fixed revision separately with the Linux patch
above. Place the binaries alongside the patched benchmark client in the
fixed checkout. Run from its root.

```sh
BIN=./candidate python3 bench/local/check_oversize.py
SERVERS="./before ./candidate" BLOCKS=8 COUNT=256 python3 bench/local/oversize.py > pairs
```

Each JSON row gives block, split offset (zero means one application send),
server, iterations, direct misses, median ns and p99 ns. One iteration sends
65,000 bytes by TCP, checks retirement, replaces with eight bytes over TCP,
then verifies the registered read or falls back to TCP. Split cases add a
PING round trip on another socket after byte 32,768. TCP_NODELAY is enabled.
The test rejects blocks approaching session expiry. A single revocation can
cause subsequent misses in the same block.

| ARM64 Linux, eight blocks | Before | Fixed |
| --- | ---: | ---: |
| Original length sweep failures, 100 fresh sessions | 6 | 0 |
| Single send, misses / 2,048 | 767 | 0 |
| Single send, median block p99 | 141.60 µs | 139.83 µs |
| Forced split, misses / 2,048 | 2,048 | 0 |
| Forced split, median block p99 | 249.21 µs | 194.46 µs |
| Warm registered GET loop | 21.10 ns | 20.75 ns |
| Registered SET loop | 25.16 ns | 25.42 ns |

The original sweep runs the first length loop in check_values.py through
the final zero-length replacement. The warm controls use handles.py with
WORK="get set", 12 blocks of 65,536 operations per build, alternating
build order every two blocks. Small differences in these controls do not
establish a speedup. Testing covered the same ARM64 VM and native macOS.

## Native Linux x86-64 screening

From a clean committed checkout on a trusted Linux x86-64 host with CX16,
Blood 0.0.19, Clang 19, GNU libatomic, Python 3, Git and binutils, run

```sh
VARIANT=inline CC=clang-19 bash bench/linux/x86.sh
```

The script builds HEAD in an isolated directory. The local-arm64.patch
experiment now also accepts x86-64 when the compiler enables CMPXCHG16B.
The default server and mapping sizes are unchanged. The launcher must
still own the server and shared descriptors. Do not pass them to untrusted
clients. Keep the client and server ABI in sync.

Clang's inline 16-byte atomic load used a locked CMPXCHG16B on x86-64 in
the inspected build. That instruction also requests write access to the
cache line. The dispatch client asks GNU libatomic to select the load
implementation for the CPU. See [GCC's x86 feature selection](https://github.com/gcc-mirror/gcc/blob/master/libatomic/config/x86/init.c).
The inline and dispatch clients use sequentially consistent loads, the same monotonic clock
and the same 16-byte compare-exchange to commit a SET. Neither caches a
grant across requests. Both rely on the existing wake pipe to park.

Each mode runs the concurrent snapshot test and the handles, binary,
pipeline, oversized value, variable value and idle checks. Each timed
attempt alternates client order over six rounds with two blocks per mode
per round. Each block makes 65,536 synchronous iterations over 256 random
registered keys with eight-byte values. The native loop checks each GET.
A separate TCP connection checks the final state. Inclusive costs also
cover registration, open, warmup and drain. Dataset loading, preparation
of the inputs and TCP verification are outside both timers.

The table reports medians of block means in ns per iteration. A paired
iteration writes and reads back the same key. No per-request percentiles
are implied. These trials measure trusted same-host access. Production
TCP performance needs a separate load generator and a representative
network, key distribution and payload mix.

[Attempt 1](https://github.com/armancharan/bcache/actions/runs/52953566198/attempts/1)
used an AMD EPYC 9V45 on Azure. [Attempt 2](https://github.com/armancharan/bcache/actions/runs/52953566198/attempts/2)
used an Intel Xeon 6975P-C on AWS. Both exposed four vCPUs on two cores.
Both used Ubuntu 24.04, Clang 19, Blood 0.0.19 and the same code at 8d74e7a.
The temporary workflow commit was bf5043c. [Raw registered blocks](x86.csv)
pair within attempt by command and block. CI placement was uncontrolled.

| CPU | Load | GET | SET | SET + GET | Inclusive GET | Inclusive SET |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| AMD | Inline | 26.80 | 32.36 | 58.98 | 36.86 | 36.26 |
| AMD | Dispatch | 22.26 | 28.72 | 51.02 | 33.03 | 32.22 |
| Intel | Inline | 27.58 | 35.15 | 62.12 | 40.06 | 41.33 |
| Intel | Dispatch | 25.61 | 31.23 | 56.23 | 37.95 | 36.21 |

Dispatch won all 24 matched blocks per workload. All registered blocks
had zero fallbacks. The 200 ms and 250 ms idle observations recorded zero
main-thread CPU time. All correctness checks passed on both machines.

### One validated write per registered SET

On the Xeon the dispatched SET was still above 30 ns. For a fixed-width
write, the initial load is only an expected value for the final CAS. The
x86-64 experiment reads its two halves separately. A mismatch fails before
any staging space is released. Success requires the entire 128-bit image,
including ownership and generation, to match. GETs still take an atomic
snapshot. The deadline, grant check, server and shared layout are unchanged.

[The matched Xeon run](https://github.com/armancharan/bcache/actions/runs/52954275105)
at 68035f8 measured 31.08 to 28.45 ns per SET and 56.02 to 53.66 ns
per verified SET/GET pair. All 12 SET block means were below 30 ns
(28.25–29.01 ns). GET moved from 25.60 to 25.49 ns. Including registration
and session costs, GET and SET were 39.44 and 36.58 ns. This is the
default comparison in the x86 experiment. The public server still requires
the experimental patch and matching launcher to use this path.

### Same-run Redis controls

Place a release build of Redis 8.12.2 on PATH. From the repository root run

```sh
COMPARE_REDIS=1 CC=clang-19 bash bench/linux/x86.sh
```

The loopback TCP comparison uses six randomized blocks per server and
operation. The native TCP driver sends a single command and verifies
the entire reply before the next send, with TCP_NODELAY and persistence
off. It times each round trip. Both servers use the same pre-encoded trace,
16,384 populated keys and 256 active keys as the registered test. Server
setup, loading, warmup and final verification are outside the TCP timer.
Timing includes client and server work, transport and scheduling. The
registered client uses one timer per block. A direct SET can acknowledge
before the server folds the write into its ordinary keyspace. The inclusive
cost accounts for the final drain.

The saturation control uses five blocks of 65,536 alternating SET/GET
requests, one outstanding request per connection with a distinct key per
client. Throughput is the median across blocks and tail latencies pool all
samples in that mode. No run uses pipelining in the measured loop.

[Run 1](https://github.com/armancharan/bcache/actions/runs/52954624332/attempts/1)
and [run 2](https://github.com/armancharan/bcache/actions/runs/52954624332/attempts/2)
used revision 2d395e6 on two different four-vCPU Azure runners. Each
row compares servers on the same VM. [TCP blocks](x86-tcp.csv) and
[registered blocks](x86.csv) use run ID 52954624332. Mode guess is the
speculative SET client. Main-thread idle CPU samples were zero. Registered
readback, expiry, revocation and concurrency checks passed.

| CPU | Command | Redis TCP µs | bcache TCP µs | Registered loop ns | Registered inclusive ns |
| --- | --- | ---: | ---: | ---: | ---: |
| EPYC 9V45 | GET | 22.660 | 21.735 | 21.19 | 29.58 |
| EPYC 9V45 | SET | 22.566 | 22.049 | 26.70 | 28.93 |
| EPYC 9V74 | GET | 26.603 | 25.664 | 26.38 | 38.20 |
| EPYC 9V74 | SET | 26.834 | 25.295 | 31.75 | 35.38 |

| CPU | Clients | kops/s bcache / Redis | p99 µs bcache / Redis | p99.9 µs bcache / Redis |
| --- | ---: | ---: | ---: | ---: |
| 9V45 | 64 | 114.1 / 110.8 | 749 / 732 | 1,136 / 1,160 |
| 9V45 | 256 | 110.8 / 108.3 | 2,621 / 2,863 | 3,825 / 4,731 |
| 9V74 | 64 | 91.7 / 89.9 | 767 / 1,275 | 1,398 / 1,439 |
| 9V74 | 256 | 90.0 / 88.2 | 2,975 / 4,766 | 5,064 / 5,909 |

Throughput differences over TCP were small. Switching to direct registered
access removes the per-command socket round trip. The resulting ratio
includes that change of API, communication and accounting. A sub-30 ns
write took compatible hardware even in this small working set.

### How much of a synchronous TCP request can the engine save?

Run the same experiment with PLACEMENT_TRIAL=1 and COMPARE_REDIS=1.
The [corrected comparison](https://github.com/armancharan/bcache/actions/runs/52956481318)
used an Intel Xeon Platinum 8370C, Clang 19, Blood 0.0.19 and Redis
8.12.2. The driver now requires every server in each randomized block.
An initial three-way run incorrectly chose two of three servers and is
excluded. Earlier two-server controls always ran both.

The replay process reads exactly one fixed-width request and sends the
precomputed response from memory. It performs no RESP decoding, lookup,
mutation or readiness polling. This is a transport control, not a usable
server or a universal lower bound. Times below are medians of five block
means, 16,384 requests each, in µs. [Raw blocks](placement.csv)

| Client and server | Command | Redis | bcache | Replay |
| --- | --- | ---: | ---: | ---: |
| Scheduler default | GET | 32.19 | 29.36 | 27.28 |
| Scheduler default | SET | 31.75 | 29.74 | 27.23 |
| Separate guest cores | GET | 29.12 | 27.84 | 25.10 |
| Separate guest cores | SET | 29.06 | 27.40 | 25.16 |
| Same guest CPU | GET | 12.13 | 11.33 | 9.11 |
| Same guest CPU | SET | 12.48 | 11.31 | 9.08 |

Even the precomputed reply took 85–86% of Redis time at default placement.
Same-CPU placement substantially reduced latency for both engines. It also
forces them to share one CPU and may hurt concurrent workloads. No affinity
change ships in the server.

In the separate 65,536-request comparison on this same runner, bcache TCP
averaged 28.97 / 29.81 µs for GET / SET and Redis TCP 30.75 / 30.58 µs.
Direct registered GET / SET measured 20.55 / 29.49 ns in the loop and
37.87 / 34.98 ns inclusive. At 256 concurrent TCP clients, bcache sustained
88.5k requests/s and Redis 81.9k, with pooled p99.9 of 4.65 and 6.62 ms.

### Production qualification

Choose the CPU family and VM class used by the target deployment. Record
the image digest, kernel, CPU topology, cgroup limits, affinity, compiler,
Redis build, persistence settings and clock source. Recreate the VM and
repeat the same binary pair to measure variation across hosts. A dedicated
CPU allocation helps separate the software effect from host contention.

For trusted local use, keep both processes on the same host and compare
same-core, separate-core and unpinned placement. Report short bursts and
session setup separately. For the ordinary Redis protocol, place a second
client VM at the expected network distance, record baseline RTT, and use
the intended value sizes, key popularity, TTLs, write mix and offered
load. Compare throughput at a fixed tail-latency target. Repeat with the
deployment's durability settings before claiming production speedups.
