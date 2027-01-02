For the corrected build and remaining failures, see [RC2 qualification](rc2/README.md).

# One Linux executable across the session trials

The candidate is the Linux x86-64 executable from `be638490382ee2596117b1e2457cb48a5c523550`.
A [single build](https://github.com/armancharan/bcache/actions/runs/53301658729)
produced this SHA-256 digest.

```text
3569f63807c08d232eb21c23898c77c59fa0477dc960f230ad34b179f232c9f8
```

The [repeat](https://github.com/armancharan/bcache/actions/runs/53301862986)
downloaded that package and checked its digest before execution. Each job
built Redis 8.12.2 with jemalloc 5.3.0 from the same source archive.
The CPU models below describe shared virtual runners. All performance
trials use TCP loopback with persistence off. Neither product had an
application memory ceiling or eviction policy configured.

## Where the memory difference matters

With 1,000,064 initial sessions, a client scheduled 2,097,152 operations
at 48,000/s for about 44 seconds. One in eight operations replaced an
expired key under a new name. The other operations refreshed, missed or
updated active sessions. The client checked every response, then validated
the live values, remaining lifetimes, absence of retired keys, exact
population, expiration count and zero evictions.

| Server memory limit | bcache completed | Redis completed |
|---|---:|---:|
| 224 MiB | 4/4 | 0/4 |
| 256 MiB | 4/4 | 0/4 |
| 320 MiB | 4/4 | 4/4 |

Each row includes two trials on a Xeon 6975P-C and two on an EPYC 9V45.
The container limit covered the server alone, with swap disabled. All
eight incomplete Redis trials had a Docker OOM kill and exit 137.
At 320 MiB the four bcache peaks ranged from 193.1 to 193.7 MiB,
compared with 299.8 to 300.8 MiB for Redis. These are cgroup peaks.
They do not establish safe deployment limits or long-term capacity.

**Load matters.** On the Xeon at 917,504 initial sessions and a 256 MiB
cap, both completed all six trials. At 96,000/s Redis had lower scheduled
p99 in both pairs, about 153–154 µs against 179 and 339 µs. At 32,000
and 64,000/s bcache had lower scheduled p99 in all four pairs. See the
[raw capped trials](capacity/paced).

## Where batching matters

On two EPYC 9V45 jobs, eight clients exercised 1,048,576 sessions.
Each row is the median of seven fresh processes per server, with order
shuffled in each pair. Each process handled 262,144 operations.
Latency covers a whole batch. RSS comes from smaps_rollup after the run.

| Job and batch | Operations/s bcache / Redis | p99 µs bcache / Redis | RSS MiB bcache / Redis |
|---|---:|---:|---:|
| First, 1 | 108,882 / 98,605 | 129 / 114 | 206 / 279 |
| Repeat, 1 | 110,195 / 99,067 | 131 / 122 | 206 / 279 |
| First, 16 | 786,562 / 498,118 | 274 / 546 | 206 / 279 |
| Repeat, 16 | 752,942 / 487,247 | 283 / 572 | 206 / 279 |

Both comparisons favor bcache on memory and throughput. Redis won
individual p99 in 12 of 14 pairs. bcache won batched p99 in all 14.
Across the [four application flows](../flows.md), bcache used less RSS
in every pair. The transactional limiter lost throughput in all 28 pairs,
including batches. A limiter operation includes four protocol commands.

In a separate Xeon job with 32 persistent connections, one command in
flight per connection and jittered arrivals, bcache had lower scheduled
p99 in all 14 pairs across 60,000 and 80,000 commands/s. At 80,000/s
the medians were 167 vs 173 µs at p99 and 598 vs 976 µs at p99.9.
Each run covered 2,097,152 commands. This [mixed workload](../steady.md)
has different commands and a different arrival model from session churn.

## Audit and reproduce

Run `python3 bench/linux/pinned/report.py` from the repository root.
The report checks the recorded digest, workload coverage, seed sets and
paired rows. It prints bcache and Redis medians followed by counts of
paired wins in column order. Higher throughput, lower latency, lower
memory and lower CPU time per operation each count as a win. For paced
traffic compare latency at equal load. Tiny completion-rate differences
are not evidence of additional headroom. The capped trials print both
outcomes for each limit. The raw logs preserve timings in ns and bytes.
A recorded checksum alone cannot attest to another machine's execution.

For a new comparison use the [Linux setup](../flows.md#reproduction) with
the pinned source, Blood 0.0.19 and Clang 19. Build once, retain that
binary and its digest, and distribute the same file to each job. Use
`sha256sum -c` against your own saved digest before and after each job.
The test client requires the matching hiredis library and client.dylib.
Use absolute paths to the Redis executables. Run these jobs separately.

```sh
export PYTHONPATH=bench/local BIN=./bcache
BLOCKS=7 SEED=3301 python3 bench/linux/flows.py
BLOCKS=7 SEED=4201 SIZES="65536 1048576" python3 bench/linux/sessions.py
```

The repeat used 3501 and 4401. For the [capped test](../sessions.md#reproduce)
use `python3 bench/linux/session_cap.py 2 refill` on both hosts and
`python3 bench/linux/session_cap.py 2 paced` on the Xeon. This intentionally
exhausts the disposable server container's budget. The [steady trial](../steady.md)
used its documented settings with seed 1500. Do not combine medians across
unlike jobs. The results qualify these particular measurements. They do
not establish compatibility, crash survival or production readiness.
