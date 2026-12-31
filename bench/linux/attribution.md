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
