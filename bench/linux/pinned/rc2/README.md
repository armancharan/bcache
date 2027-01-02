# Linux session cache qualification

**Release blocked.** The [suite](suite/suite) executed 1,366 tests.
1,362 passed, four failed and none were skipped. The strongest reason
to run a disposable trial is the server memory budget for expiring
sessions. The results do not support a general Redis replacement claim.

## What failed

- Two DEBUG comparisons differ because the default Redis build advertises
  jemalloc controls. This Linux bcache build uses libc.
- MEMORY MALLOC-STATS differs in RESP3 reply type.
- The Linux `--check-system` output and exit behavior differ.

The [earlier executable](../README.md) had nine failures in 1,365 tests.
The [GEO](https://github.com/armancharan/bcache/pull/113) and
[Lua](https://github.com/armancharan/bcache/pull/114) fixes removed five
failures and added one regression test. The four remaining comparisons
are still enforced against the standard Redis 8.12.2 build.

## One build across all measured workloads

[Linux x86-64 run](https://github.com/armancharan/bcache/actions/runs/53306412255)
built bcache once with Blood in release mode from
`a54aa96fa2961efe47c3e11e443e86cc7eb5d88d`.
The SHA-256 of the executable is
`2db6b1701499c6898828939e8ae7ec5e11b73f8783ab965f6b3153cc02edb8dd`.
See the [rebuild and runtime checks](runtime/README.md) before using this binary.
Each job recorded the digest. Redis 8.12.2 with jemalloc 5.3.0 was
built locally on each hosted runner. Throughput tests use loopback TCP,
no persistence and separate client and server processes. Hardware and
host load can vary between jobs.

### When the extra memory changes what fits

The [capacity](capacity/refill) and [repeat](repeat/refill) jobs started
with 1,000,064 expiring sessions and scheduled 2,097,152 operations at
48,000/s. One in eight replaced an expired session under a new identifier.
At each limit the server ran twice on an EPYC 9V45 and twice on a Xeon
6975P-C under a cgroup v2 memory limit with swap disabled.

| Server limit | bcache completed | Redis completed |
|---|---:|---:|
| 224 MiB | 4/4 | 0/4 |
| 256 MiB | 4/4 | 0/4 |
| 320 MiB | 4/4 | 4/4 |

The eight incomplete runs were OOM kills. At 320 MiB the cgroup peaks
were 193.2–194.2 MiB for bcache and 300.1–301.8 MiB for Redis. The
[client](../../flows.c) checks replies, final values, deadlines,
expired keys and zero evictions. These are short runs without application
memory ceilings. Do not size a deployment from the smallest passing cap.

Both products also fit [917,504 sessions](capacity/paced) at 256 MiB.
At 32,000/s Redis had lower scheduled p99 in both trials. At 96,000/s
both fell behind, with scheduled p99 above 230 ms in every trial even
though service p99 stayed below 0.2 ms. Client scheduling lag matters.

### How fast are eight clients?

For [session turnover](../../sessions.md) with 1,048,576 live sessions,
each client owns its key range. Depth counts operations per batch.
Each cell shows bcache followed by Redis. Figures are medians of seven
runs per server with shuffled order. Latency is p99 for a whole batch.
RSS is measured at the end and excludes the client.

| Host | Depth | Operations/s | Batch p99 (µs) | RSS (MiB) |
|---|---:|---:|---:|---:|
| [EPYC 9V74](tcp/sessions) | 1 | 104,450 / 91,574 | 130 / 127 | 206 / 279 |
| EPYC 9V74 | 16 | 721,442 / 430,096 | 302 / 687 | 206 / 279 |
| [Xeon 6975P-C](repeat/sessions) | 1 | 156,749 / 121,886 | 94 / 104 | 206 / 279 |
| Xeon 6975P-C | 16 | 907,143 / 497,691 | 242 / 502 | 206 / 279 |

At depth 16 the ratios of median throughput were 1.68× and 1.82×.
At depth one the EPYC had worse p99 despite higher throughput.
[Adding about 500 µs to the round trip](../../delay/README.md) on
another host reduced the depth-one gain to 1.4%.

The [transactional limiter](../../flows.md) lost throughput in every
depth-one pair on [EPYC](tcp/flows) and [Xeon](repeat/flows). At depth
16 it was about 11% slower on the EPYC and essentially tied on the
Xeon. The same files include profile, listing and session workloads.

### What changes under sustained mixed traffic?

In a [separate job](https://github.com/armancharan/bcache/actions/runs/53306890378)
on a Xeon 6973P-C, 32 connections each kept at most one request in
flight. The [workload](../../soak.md) mixed GET hits, misses and SET EX
at 60,000 commands/s total. Both servers kept up in both half-hour
runs each. The client checked 436,207,616 timed replies across all four
runs and verified final state.

The [table](soak/table) shows scheduled p99 of 150 and 153 µs for
bcache versus 152 and 157 µs for Redis. Median server RSS was
39.4–39.5 MiB versus 44.1 MiB. Server CPU was 50.5–51.4% versus
52.9–53.9% of one core. The latency differences are small and this
fixed-rate test does not measure maximum throughput.

## What survived recovery checks

The same executable completed the [hour-long expiry check](long/hour),
[RESP2 and RESP3 client checks](recovery/check_flows), [Docker restart
and SIGKILL rehearsal](recovery/container), [interrupted full
sync](recovery/full_sync), [writeback faults](recovery/writeback)
and [simulated disk failures](recovery/power_cut). Physical power loss
was not tested. A [separate offline rehearsal](../../snapshot/README.md)
verified transfer back to Redis for expiring strings.

## Audit the results

From the repository root, run

```sh
python3 bench/linux/pinned/qualification.py
```

This checks the recorded executable digests and expected outcomes, recomputes
the measurement tables and prints the outstanding failures. Its success
means the archive is consistent. The release gate remains red.
