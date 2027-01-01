# Parallel SETs with ordered worker selection

## Overview

Two workers substantially improved bcache throughput and batch p99
over one on both x86-64 hosts. They did not produce a 10× lead over
equally partitioned Redis. The largest ratios depend on how clients
switch workers. This is a client-side prototype with **multiple
independent ports**. The single-server product is unchanged.

Median million SETs/s on EPYC 9V74, two workers per product, 50 clients,
depth 256, 128-byte binary values. Latencies are full-batch p99 in ms.
Memory is total server PSS in MiB.

| Placement | Command | bcache | Redis | Ratio | p99 bcache / Redis | PSS bcache / Redis |
|---|---|---:|---:|---:|---:|---:|
| Local | SET | 12.394 | 3.329 | 3.72× | 1.89 / 5.21 | 17.80 / 25.03 |
| Local | SET EX | 11.178 | 2.418 | 4.62× | 2.00 / 7.27 | 18.44 / 27.29 |
| Rotate | SET | 12.493 | 2.164 | 5.77× | 1.90 / 7.97 | 17.84 / 26.30 |
| Rotate | SET EX | 11.216 | 1.875 | 5.98× | 2.19 / 10.44 | 18.48 / 28.58 |
| Skew | SET | 9.011 | 2.293 | 3.93× | 2.59 / 8.80 | 17.86 / 26.32 |

Use **local** as the comparison for a partition-aware deployment.
For plain SET, summed main-thread CPU divided by elapsed time was
1.92 cores for bcache and 1.91 for Redis. With rotating clients
the medians were 1.96 and 1.26. Both products got the same traffic,
but the schedule left more Redis capacity unused. No causal claim
about the Redis internals follows.

- On EPYC with local clients, moving from one to two bcache workers
  raised plain throughput from 6.767 to 12.394 million/s and reduced
  p99 from 3.78 to 1.89 ms. PSS rose from 16.98 to 17.80 MiB.
  With EX 3600 throughput rose from 6.182 to 11.178 million/s.
- At depth one, local two-worker throughput was only 1.03× Redis.
  The bcache p99 was slightly higher at 338 vs 324 µs. Each request
  still pays for a round trip.
- On Xeon 6975P-C rotating clients raised plain bcache throughput
  from 7.615 to 14.067 million/s with two workers. Redis reached
  2.575 million/s on two. The plain lead was 5.46× and the expiry
  lead was 5.43×. Sending 75% to one worker cut the plain lead to
  3.49×. The Xeon pilot did not measure local clients.
- The ARM64 VM repeat reached 19.334 million plain SETs/s on four
  local workers against 6.525 for Redis, a 2.96× lead. With two,
  the rates were 15.258 and 3.973. Comparing four bcache workers
  against one Redis server would wrongly suggest more than 10×.

## Problem

The [earlier owner test](owners.md) compared individual commands. For
deep pipelines, one server core was busy and even the client was near
the [10× CPU budget](execution.md). Independent keys can use different
cores, but a client that sends later commands to another process before
the earlier commands finish can expose reordered writes. A multi-key
write split across owners can also expose partial results.

## Solution

Use the same client-side schedule on both products. Split the 16,384
CRC16 slots into fixed contiguous ranges. Each range belongs to one
stock process serving its reads, writes and expirations over its own TCP
port. There is no proxy, single server address or shared table.

- Precompute routes for the generated untagged keys. A pipeline stays
  within one range. Each logical client has at most one outstanding
  pipeline and a persistent connection per worker it visits. Advance
  only after checking every byte of the current replies. Stop the
  affected driver on malformed replies, EOF or timeout. An ambiguous
  write is never retried automatically.
- The test helper checks the whole key set before issuing MSET or
  MULTI/EXEC. It rejects a cross-worker pair before sending any bytes.
  The underlying servers do not enforce the routing contract. A client
  bypassing it could write the same key on two workers. An ordinary
  pipeline is not a transaction.
- [Checks](check_ordered.py) hold back the final byte, inject a wrong
  byte and disconnect. A separate connection issues MGET during
  alternating MSET and MULTI/EXEC updates. Check both fields, final
  state and absence of side effects on rejection. These checks sample
  concurrent observations. They do not prove distributed atomicity.

This is a bounded experiment for applications with partitionable data.
A caller needing operations across arbitrary keys must keep those keys
on the same server. There is no live resharding, recovery protocol,
cross-worker transaction or transparent routing for arbitrary RESP.
Changing the worker count requires redistributing data.

## Notes

[Raw measurements](ordered.csv) use identical request bytes and
precomputed routing for bcache and Redis at each worker count. The
timed loop includes choosing the next socket, TCP and complete reply
verification. Trace generation, CRC calculation, connections, warming
and final readback are outside the timer. Two pinned client threads
each drive 25 logical clients. Elapsed time spans the earliest start
through the last finish. Batch latency runs from first send attempt
through final reply. Server CPU sums main-thread scheduled time.
Summed proportional set size (PSS) accounts for shared mappings and
excludes clients and kernel socket memory. RSS double-counts shared
pages across processes.

Every fresh trial preloads 65,536 16-byte keys. Each client writes
random binary 128-byte values to its own subset with replacement.
Each depth-256 trial uses 1,638,400 SETs, repeating 16 batches per
client eight times. Depth one uses 51,200 SETs, repeating 256 requests
four times. EX 3600 renews existing deadlines. Each worker is checked
for exact SET count, DBSIZE, every final value and sampled TTLs. The
timed streams have no cross-client key contention. The atomicity checks
run separately.

- **Rotate** visits slot quarters 0, 2, 1, 3 with staggered starts.
  Each client switches workers on every batch at two or four workers.
  Fifty clients need 100 or 200 data connections respectively.
- **Skew** visits 0, 2, 1, 0. With two workers one gets 75% of batches.
  With four workers one receives half and one receives none.
- **Local** assigns each client to one quarter. Fifty connections
  suffice at every worker count. Its key sequence and working set
  per batch differ from rotate, so differences cannot be attributed
  entirely to switching. Within each pattern the same trace runs at
  every worker count.

Both products use loopback TCP, snapshots and append-only persistence
off, and identical CPU placement. Worker count and product order
are shuffled per block. Linux x86-64 uses shared GitHub runners and
seven blocks per case. The ARM64 Linux VM uses five and libc Redis.
Medians summarize trials. The ratios are ratios of median throughputs.

[The Xeon pilot](https://github.com/armancharan/bcache/actions/runs/53139320335)
used server CPUs 0 and 1, clients 2 and 3.
[The EPYC repeat](https://github.com/armancharan/bcache/actions/runs/53139409605)
used server CPUs 0 and 2, clients 1 and 3. Each runner reported two
physical cores with two hardware threads each. The client and server
threads shared cores. The VM used servers 0–3 and clients 8 and 9.
The pilot CSV maps schedule labels 0 and 1 to rotate and skew.
See the [pilot source](https://github.com/armancharan/bcache/tree/3f73e9a06856fd5348fb7d57dedd4d7f5f3e25b3)
and [repeat source](https://github.com/armancharan/bcache/tree/e15d125ae86f4063fc21d8a04329f0863ef1fcbe).

From the root on Linux with at least four available logical CPUs,
Blood 0.0.19, Clang 19 and Redis 8.12.2 on PATH, run

```sh
export BLOOD_CC=clang-19
blood check .
blood --frozen build --release bcache.main -o bcache
clang-19 -O3 -Wall -Wextra -Werror -shared -fPIC bench/linux/service.c -o service.so
python3 bench/linux/check_ordered.py
BLOCKS=7 python3 bench/linux/ordered.py
```
