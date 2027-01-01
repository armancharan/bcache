# Transparent routing over one TCP endpoint

## Overview

Keep this as an experiment. An ordinary client can send a pipeline
of SETs for unrelated keys through one TCP port without knowing the
worker map. The best native layout in the repeat improved throughput
over direct bcache but more than doubled CPU per command. It did not
reach 10× Redis. The supported protocol is limited and the coordinator
has no crash recovery.

Median results on the EPYC 9V74 repeat, 50 clients, depth 256,
128-byte warm overwrites. Throughput is million SETs/s, p99 is ms
per completed pipeline, and memory is total server PSS in MiB.
Routed rows use the same repeated-frame coordinator on both products
with two workers and a maximum of 64 client turns per publication.

| Command | Layout | bcache | Redis | Ratio | p99 bcache / Redis | PSS bcache / Redis |
|---|---|---:|---:|---:|---:|---:|
| SET | Direct | 5.683 | 1.748 | 3.25× | 3.34 / 10.27 | 16.99 / 22.10 |
| SET | Routed | 6.678 | 2.589 | 2.58× | 2.60 / 6.39 | 21.32 / 25.85 |
| SET EX | Direct | 5.547 | 1.256 | 4.42× | 3.19 / 13.41 | 17.59 / 24.52 |
| SET EX | Routed | 6.024 | 2.023 | 2.98× | 2.78 / 8.46 | 22.25 / 27.97 |

- Plain bcache throughput rose 17.5% by ratio of medians and won all
  seven pairs against direct bcache. EX 3600 rose 8.6% and won five.
  The direct comparison changes the CPU budget. Summed CPU time grew
  from 176 to 363 ns per plain SET and from 180 to 400 ns with expiry.
  The coordinator alone used 139 ns per plain SET. To beat routed Redis
  by 10× at 2.589 million/s, any single serial step would need to
  finish in about 39 ns per SET.
- One routed bcache worker managed 3.778 million plain SETs/s at
  window 64. Adding a second reached 6.678. With the original scalar
  parser on the same runner, two workers reached 5.497. Capping the
  repeated-frame path at eight client turns reduced it to 5.567.
- At depth one the two-worker endpoint achieved about 131,000 plain
  SETs/s against 145,000 on direct bcache and 133,000 on direct Redis.
  Routed Redis achieved about 121,000. Do not generalize deep
  pipeline performance to synchronous clients.
- The initial EPYC 7763 experiment used the scalar parser. With two
  bcache workers, raising the window from one to eight to 64 moved
  plain rates from 2.263 to 3.715 to 4.026 million/s. Direct bcache
  reached 6.316. The faster parser was tested on a different host,
  so use the scalar control in the repeat to compare parsers.
- The ARM64 VM repeat was mixed. Two workers at window 64 with
  repeated-frame parsing reached 6.935 million/s plain and 9.051
  with expiry, compared with 8.048 and 6.189 for the scalar control.
  Do not assume a consistent gain across machines.

## Problem

[Client-side partitioning](ordered.md) can keep two workers busy, but
clients have to know the partition map. An operation touching keys
on different workers cannot simply be split into independent requests.
A reader could otherwise observe part of a multi-key change. The
[execution measurements](execution.md) also suggest that a single
routing thread could consume most of the CPU budget for 10× Redis.

## Solution

The [experimental coordinator](endpoint.c) accepts ordinary RESP2
arrays of bulk strings on one loopback TCP port. It sends real commands
to unmodified server processes. Only the coordinator has permission
under the experiment's protocol to change worker state. The harness
uses separate connections for verification. This isolation is an
assumption, not an access control mechanism. Use disposable local
workers only.

1. Assign a serial order by client turn and then wire order. Each
   plain SET or SET with a supported EX or PX option goes to one
   worker chosen from the entire binary key. The choice is stable for
   the run. Preserve order on that worker's TCP stream. Different
   workers can execute concurrently.
2. Accumulate up to 32 KiB per worker, sending full buffers early.
   Before publishing a group of replies, send all remaining buffers,
   then check every worker OK. Also drain at 8,192 staged writes and
   before reads. The window in the data is a limit on client turns
   per publication, with no wait to fill it. Window 64 covers at most
   50 active writers in this workload.
3. Validate an entire MSET before staging any of it. Stage pairs in
   order, including duplicates. Nobody can read through this endpoint
   until the writes finish. A single GET drains earlier writes.
   MGET reads while other commands are paused. Expiry can still
   remove keys, so repeat scans until two consecutive scans agree.
   With no independent writers or resurrection, the results agree
   at the boundary between those scans.
4. Queue plain GET and SET in MULTI. EXEC reads the pre-state with
   the same snapshot procedure, overlays earlier queued writes on
   later reads, and finishes all writes before another client runs.
   DISCARD drops the queue. Invalid queued operations abort EXEC.
   A pipeline without MULTI retains ordinary command semantics.
5. The repeat parses the first SET and checks every byte outside the
   key and value against that template before consuming another.
   A changed option, length or framing falls back to parsing. Routing
   and confirmation still happen per command.

### Limits

This is a benchmark prototype, separate from bcache's product server.
Each run owns all its workers. A failed worker write, timeout or bad
reply stops the coordinator. There is **no rollback** of writes already
applied to individual workers. Discard the entire group after failure.
Do not reconnect a new coordinator to those workers. No durable commit,
recovery, replica coordination, arbitrary scripts, WATCH, eviction
coordination, authentication or transparent support for other commands
is provided. Relative TTLs start on each worker. Expiry near the
deadline can differ from a single server with a single clock.

The prototype handles PING, GET, SET with optional positive EX or PX
up to nine digits, MGET, MSET and the transaction subset above. It
limits bulk strings to 512 bytes, groups to 64 keys, queues to 64
commands and one 64 KiB buffer, and connections to 64. Each connection
has fixed 64 KiB input, output and queue buffers. Malformed input can
close the connection. Unsupported operations return experimental
errors. Client output is nonblocking and bounded. Worker reads and
writes are blocking with socket timeouts. A slow worker or large read
can delay everyone. The benchmark measures SET; reads are correctness
checks and the synchronous read path is unsuitable for performance claims.

## Notes

[Raw samples](endpoint.csv) compare both products with identical traces
at every layout. Direct means one ordinary TCP server. Routed means
one front end plus the given number of workers, one TCP connection per
worker. All costs include the coordinator where present. Compare the
same worker count and window across products. Compare each product
to its own direct result to estimate the price of transparency.

One pinned client thread drives 50 persistent TCP connections, each
with one outstanding batch. The client has no routing metadata.
Each trial starts fresh, seeds 65,536 16-byte keys via the public
socket and writes random binary 128-byte values. The same seed is
used across products and layouts per case and block. Keys are disjoint
across clients and random across workers within pipelines. Depth 256
uses 1,638,400 overwrites, repeating 16 batches per connection eight
times. Depth one uses 25,600 overwrites, repeating 256 requests twice.
EX 3600 measures renewals. Snapshots and append-only logging are off.
Order of cases, layouts and products is randomized within blocks.

Time covers the first client poll through the last checked response.
Batch p99 measures from the first send attempt through the entire
reply. CPU is main-thread schedstat summed across workers and the
front end. Memory is summed server PSS after the timed run, excluding
clients and kernel buffers. Every response, aggregate SET count, all
final values and placements, database sizes, sampled TTLs and public
GET samples are checked. [Additional checks](check_endpoint.py)
exercise cross-worker transactions, concurrent observations, fragmented
input, binary values, half-close draining, expiry and worker loss.
These observations cover the bounded protocol above.

[Initial run](https://github.com/armancharan/bcache/actions/runs/53140908942)
and [source](https://github.com/armancharan/bcache/tree/6cf1ee902497986c02a87a1b4c1a1da7daa07f87)
use the scalar parser. [Repeat](https://github.com/armancharan/bcache/actions/runs/53141056303)
and [source](https://github.com/armancharan/bcache/tree/8f2ca0958522b62882f4adfb453a588a626463a8)
include a matched scalar control and the repeated-frame parser
(labelled run). Seven blocks per shared x86-64 runner, five per
ARM64 Linux VM run. Redis 8.12.2 uses libc in the VM.

### Reproduction

From an isolated Linux checkout with four or more logical CPUs,
Blood 0.0.19, Clang 19, Python 3 and Redis 8.12.2 on PATH, use
the repeat workflow or run these commands from the repository root.
The local client patch is only needed for the helper imported by
the harness. Apply it in a disposable checkout.

```sh
export BLOOD_CC=clang-19 BCACHE="$PWD/bcache" PYTHONPATH=bench/local
blood check .
blood --frozen build --release bcache.main -o bcache
git apply --include=bench/local/client.c bench/linux/local-arm64.patch
clang-19 -O3 -shared -fPIC -I. bench/local/client.c -o bench/local/client.dylib
clang-19 -O3 -Wall -Wextra -Werror -shared -fPIC bench/linux/service.c -o service.so
clang-19 -O3 -Wall -Wextra -Werror bench/linux/endpoint.c -o endpoint
git show c7e9a27:bench/linux/endpoint.c > scalar.c
clang-19 -O3 -Wall -Wextra -Werror scalar.c -o scalar
python3 bench/linux/check_endpoint.py
COMPARE=1 BLOCKS=7 python3 bench/linux/endpoint.py
```

Both native runners reported two threads per core. Worker CPU IDs
were 0 and 2, coordinator 1 and client 3. Hardware threads shared
physical cores. The VM used workers starting at 0, coordinator 8
and client 9. The client used the same CPU across layouts per host.
