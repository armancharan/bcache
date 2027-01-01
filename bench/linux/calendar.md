# What happens when a session expires?

## Overview

A one-hour Linux run caught a stale read on the previous build. The
server returned the original bytes and reported 11 ms remaining even
though its own TIME was 6 ms past the stored deadline. The first miss
we sampled came at +20 ms. A short benchmark had missed this.

On b296d16 a GET sent at +9 ms returned a miss. Both bcache and
Redis 8.12.2 verified the contents of all 65,536 keys before and
after expiry. Exactly 49,152 expired, 8,192 had been renewed and
8,192 made persistent. These were separate runs on an ARM64 Linux VM.
The client sampled the servers sequentially. The offsets are observations,
not bounds on latency or on how long a stale value could survive.

## Problem

The old representation subtracted an offset from each wall-clock date.
The offset could drift by up to 100 ms before the server recalibrated
it. The difference between real time and monotonic time moved by
18.9 ms during the failing run. Recalibrating also moved the date
reported for an existing key. A clock step in either direction could
change whether a read hit.

## Solution

Keep absolute expiry dates across reads, writes, copies, snapshots and
replay. Reuse the server's wall time sample. Translate a date to a
monotonic wait only when scheduling work. A transaction keeps one time.
A waiting reader resumes after the transaction's elapsed time has been
accounted for. A key is still visible at equality. A forward clock step
can leave physical cleanup pending until a wake-up. A read checks the
deadline independently of that cleanup.

The replay check covers a base that would have expired by restart.
A later PERSIST or refresh must still apply. The base and incremental
commands see zero time until replay catches up. No file conversion is
required. The representation adds a clock word to the keyspace and
saved script state and a second sum word per table for average TTL.
Dates use the same space per entry. No polling thread is added.

## Notes

On the corrected ARM64 run, process CPU samples were unchanged over
both idle periods of about half an hour. The test first checks every
value, including binary bytes, then checks the expiry counter and
remaining key count. It makes no claim about machine sleep or power loss.

The restart test ran for 60, 300, 900 and 1,800 seconds per case on
ARM64. Each round ran six disposable servers. Each restored 3,076 keys,
including the last committed transaction, after SIGKILL and a restart
across a deadline. RDB used SAVE with a deliberately lost subsequent
write. AOF used always or everysec with a same-connection WAITAOF fence
for everysec. The filesystem and OS remained available.

### Linux TCP controls

[Shared EPYC 9V74 run](https://github.com/armancharan/bcache/actions/runs/53165261629)
on Ubuntu 24.04, Blood 0.0.19, Clang 19, Redis 8.12.2. Loopback TCP
with persistence disabled. For [SET](inprocess.md), 50 connections
overwrite 128-byte values on 65,536 warm keys, two server CPUs allowed.
Each cell is the median of 13 blocks. Times cover a complete reply batch.
RSS covers the server process.

| SET workload | Millions/s before | Millions/s after | Redis millions/s | After / Redis p99 ms | After / Redis RSS MiB |
|---|---:|---:|---:|---:|---:|
| Individual | 0.147 | 0.148 | 0.138 | 0.477 / 0.551 | 19.1 / 23.6 |
| 256 plain | 7.211 | 7.277 | 1.915 | 2.85 / 9.38 | 19.2 / 24.5 |
| 256 EX 3600 | 6.400 | 6.419 | 1.307 | 3.09 / 13.20 | 19.8 / 26.9 |

The ratios reflect the whole server. Across all 27 workloads the change
from the previous bcache median ranged from −1.7% to +2.5% in throughput.
Individual mixed requests from 32 clients lost on p99 to Redis in all
seven pairs. The [limiter](flows.md) at depth 16 handled 12.9% fewer
transactions per second than Redis. These are synthetic controls on a
shared runner. The data do not establish equivalence or a general speedup.

All 693 samples use base for ebec37b, bcache for b296d16 and redis
for the reference. The raw workflow calls base “candidate” in the
flow and mixed drivers only. [SET](calendar-inproc.csv) ·
[Application flows](calendar-flow.csv) · [Read controls](calendar-read.csv) ·
[Mixed](calendar-mixed.csv).

### Reproduce

Use a clean disposable checkout at b296d16 with ebec37b in history.
Follow the [Linux setup](inprocess.md#reproduce) through service.so.
Use redis-py 6.4.0 and the Redis 8.12.2 server and CLI on PATH.
The controlled test archives HEAD and changes only its temporary copy.
The real-time scripts use fresh loopback servers. Allow about 61 minutes
for the idle check and 51 minutes for the combined restart checks.

```sh
set -eu
export PYTHONPATH=bench/local BIN=./bcache BCACHE="$PWD/bcache"
python3 bench/linux/check_calendar.py
SESSION_SECONDS=3600 python3 bench/linux/check_hour.py
DURATIONS=60,300,900,1800 python3 bench/linux/check_restart.py

git restore --source=ebec37b -- src
blood check .
blood --frozen build --release bcache.main -o base
git restore -- src
blood check .
```

Continue with the [read control commands](read-controls.md#reproduction)
starting at the sed command, leaving the MGET patch unapplied. Use
nine read blocks with OFFSET=3407 and BATCHES=2048, seven flow blocks
with SEED=1171, thirteen inprocess blocks, and seven mixed blocks
with SEED=3407 and PIN_ALL=1.
