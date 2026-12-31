# Experimental local transport on macOS

This is a benchmark for one trusted application that launches its own bcache process. It requires a matching client and server. Use a private temporary directory and a fresh mapping for each server. Never expose the descriptors to other applications. The inherited mapping grants access to all of its contents. Use ordinary connections for shared or untrusted services.

Build the server as described in the project README. From the repository root with Python 3 and Clang, run

```sh
clang -O3 -Wall -dynamiclib -I. bench/local/client.c -o bench/local/client.dylib
python3 bench/local/verify.py
python3 bench/local/lifecycle.py
python3 bench/local/stress.py
```

The launcher passes a 65,664-byte mapping and a nonblocking pipe to a child. A RESP2 connection on database zero opens a service window with PING and receives PONG on close or after 500 ms. Each of 512 slots has one producer and at most one outstanding command. The server works in slices up to 100 µs and handles at most 64 commands per group. It parks on its normal event loop, rechecking for work after advertising that it is asleep. Only the producer claiming a parked server writes to the pipe.

Use only canonical, plain GET and SET frames of at most 120 bytes, with replies that fit the same limit. An empty response indicates an unsupported operation or oversized reply. Don't assume a timed-out SET failed. Stop the session and resolve the write before retrying. The harness treats timeout as a failed run. Recovery, persistent workloads and general-purpose clients are outside this experiment.

On an M2 Pro with one outstanding request and a million resident keys, replacing a socket exchange with a pipe signal reduced median GET after a 1 ms pause from 20.83 to 16.83 µs across eight matched blocks. Scheduling still dominates some cold requests.

## Optional direct reads

See [registered read costs and TCP controls](floors.md) for the separate eight-byte group experiment.

The launcher in this revision allocates an extra 256 KiB for 2,048 pairs of 64-byte entries. The server is the sole writer. A short GET hit or plain SET publishes a key and its full bulk reply before acknowledging the caller. A large replacement clears the entry. Clients check the full key, copy atomic words between matching even sequence numbers and check the epoch and session deadline. In eligible mode, standalone RESP PING and GET preserve entries. Single-key DEL and INCR invalidate the matching entry before dispatch. A standalone plain SET updates the table as described below. These exceptions require a complete uppercase frame of at most 65,536 bytes. Other commands, pipelines and partial frames revoke the table conservatively. The old mapping still works without this feature.

The key and encoded reply must fit in 46 bytes together. The server disables publication for a database with expiring keys or a configured memory limit. Misses, collisions and ambiguous snapshots fall back to the queue. Hits skip server counters and access-time updates. Use only with a live, trusted, single server. The launcher must discard the mapping on exit. This experiment has no immediate crash detection or automatic reconnect.

Run the checks above and then

```sh
python3 bench/local/check.py
python3 bench/local/traffic.py
python3 bench/local/trial.py > /tmp/bcache-local.jsonl
python3 bench/local/report.py /tmp/bcache-local.jsonl
```

Six shuffled pairs on an M2 Pro used 1,048,576 resident keys, 12-byte keys, 8-byte values and a single synchronous caller. Sleep and session setup are excluded. Both modes warm the requested set inside the same session. Each response is checked. SETs are read back over TCP.

| Warm 256-key set | Queue median | Direct median | Direct wakes |
|---|---:|---:|---:|
| 1 ms gaps | 12.749 µs | 0.292 µs | 0 of 480 |
| 10 ms gaps | 40.875 µs | 1.083 µs | 0 of 96 |

Neither mode consumed measurable median server CPU during six idle 200 ms intervals. Continuous reads from the warm set rose from 4.52 to 23.45 million/s. Uniform reads without replacement fell from 2.13 to 1.37 million/s. This experiment is useful only when keys recur within a session. Real workloads with other connections can lose the entire table frequently.

## Read your TCP write

The server records the key range of one eligible SET and executes the ordinary command. Only complete consumption and an exact `+OK` reply allow publication. The server copies the last bulk argument, including its RESP framing, into the matching or vacant line before the TCP reply goes out. Readers racing the write may see the prior value until publication. A reader starting after acknowledgement must see the new value or fall back. A full pair of unrelated keys stays intact. An oversized replacement invalidates the previous value. SET options such as NX and EX take the conservative path.

Build the previous server at 2417347 separately and pass its path as the argument. Compile the native client as above.

```sh
BLOCKS=30 python3 bench/local/after_set.py /path/to/prior/bcache > /tmp/bcache-pairs.jsonl
python3 bench/local/after_set_report.py /tmp/bcache-pairs.jsonl
```

Each pair changes an 8-byte value via TCP, waits for the real acknowledgement and reads the same 12-byte key locally. The client checks every read and verifies final values independently over TCP. It picks from 256 keys among 16,384 resident entries. Each matched block uses fresh processes and randomized build order. Timers exclude setup and sleep. Positive gaps precede SET and negative gaps precede GET. Percentiles pool individual operations. CPU columns give median process CPU µs per pair across blocks.

On an M2 Pro over 30 matched blocks per case, all 34,560 GETs hit directly, with no queue signals. TCP writes still wake the server. The table shows microseconds, previous build → write-through.

| Pause | Pairs per build | GET median | GET p99 | SET p99 | Pair p99 |
|---|---:|---:|---:|---:|---:|
| None | 30,720 | 5.625 → 0.084 | 54.875 → 0.417 | 84.542 → 67.333 | 119.541 → 67.875 |
| 1 ms before SET | 1,920 | 14.542 → 0.292 | 80.084 → 1.208 | 164.708 → 160.542 | 212.792 → 162.042 |
| 1 ms before GET | 1,920 | 11.438 → 0.250 | 82.416 → 1.875 | 145.666 → 176.458 | 187.292 → 176.708 |

Continuous SET p99 improved in 27 of 30 blocks. With a pause before GET, it improved in only seven. In a separate control without the GET, continuous SET p99 improved in 11 of 24 blocks. There is no demonstrated general write-only improvement.

A second run with 24 new seeds per case returned all 27,648 values directly. Continuous SET p99 fell from 81.7 to 54.5 µs, improving in 20 of 24 blocks. With a pause before GET it rose from 158.9 to 163.1 µs. In a separate 8-byte unrelated-write control all 46,880 GETs still hit, but TCP SET p99 rose from 178 to 239 µs for 800 paced requests. Results depend on scheduling and the surrounding traffic.

Setting `WAITS="0 8 24 48"` adds bounded client receive polling in microseconds to the benchmark. An initial eight-block screen found that polling for 48 µs increased continuous client CPU time per pair from 6.1 to 20.6 µs. The default remains a blocking receive. This is a trusted local experiment with the same session and accounting limits as above.

## Other connections

The traffic test starts each session cold and issues one unrelated command per 64 local reads. Each row uses 4,096 local GETs across 256 keys. These percentages measure local hits, independent of CPU scheduling.

| Interleaved command | Revoke on every socket command | Key-specific invalidation |
|---|---:|---:|
| None | 75.46% | 75.46% |
| TCP PING | 11.47% | 75.54% |
| TCP GET | 11.30% | 75.54% |
| TCP SET | 11.23% | 75.32% |
| Queued SET | 75.42% | 75.42% |

The lookup still compares the full key. A read prefix followed by a write must invalidate before acknowledging that write. The tests include a pipelined SET and a split SET with a RESP frame for its value.

### Interleaved TCP writes

The key-specific invalidation trial below compared 842fa21 with 2417347 before write-through. From the repository root, pass a server path, seed and TCP value size. For example, run

```sh
BIN=./bcache python3 bench/local/interleaved.py 1 1024
```

Each JSON line contains the pause in µs, GETs per TCP SET, direct hits, local wake signals, elapsed ns, server CPU ns, TCP SET times in ns and local GET times in ns. The local timer includes the probe and any queue fallback. It excludes the requested pause. The block timer includes the TCP writes, pauses and client overhead. Both timers exclude session setup and warmup. Every GET and SET reply is checked, and the last write is read back over TCP.

Ten pairs alternated build order, using seeds 1 through 10 on an M2 Pro with a fresh server per invocation, 16,384 resident keys and a warmed 256-key subset. The SET target was outside this subset. Each cell shows the previous build followed by this branch. Per-request percentiles pool the ten runs. Block times are medians.

| SET bytes | GETs per SET | Pause | GET median µs | GET p99 µs | SET p99 µs | Block ms |
|---:|---:|---:|---:|---:|---:|---:|
| 8 | 1 | 1 ms | 11.584 → 0.250 | 58.500 → 1.542 | 149.9 → 164.8 | 107.69 → 107.10 |
| 8 | 64 | none | 0.333 → 0.042 | 10.083 → 0.167 | 116.5 → 107.5 | 7.04 → 4.35 |
| 8 | 1 | none | 9.209 → 0.084 | 37.208 → 0.542 | 104.7 → 113.8 | 34.78 → 29.87 |
| 1,024 | 1 | 1 ms | 10.792 → 0.208 | 61.584 → 3.125 | 147.0 → 173.8 | 108.29 → 107.98 |
| 1,024 | 64 | none | 0.375 → 0.042 | 9.833 → 0.125 | 105.8 → 108.3 | 6.89 → 4.33 |
| 1,024 | 1 | none | 8.917 → 0.083 | 16.417 → 0.292 | 79.2 → 102.5 | 33.11 → 29.55 |

All 93,760 measured GETs hit directly. The TCP SETs still require a running server. Their p99 increased in five of six cases. Keep this experimental until the write tail and the earlier intermittent producer failure are understood.

## Choosing a mode

Use the queue directly for a known one-pass scan. To measure how risky automatic selection is, try

```sh
python3 bench/local/policy.py > /tmp/bcache-mixed.jsonl
python3 bench/local/policy.py --shift > /tmp/bcache-shift.jsonl
python3 bench/local/policy_report.py /tmp/bcache-mixed.jsonl
python3 bench/local/policy_report.py /tmp/bcache-shift.jsonl
```

Each 8,192-request block starts cold. The benchmark-only policy disables direct reads for the remainder of the block if fewer than 64 of its first 512 GETs hit. The switch closes the session and reopens it without the table. Times include session control and the cost of the switch. Six repetitions on an M2 Pro gave these median rates in millions of GETs per second.

| Workload | Queue | Direct | Automatic |
|---|---:|---:|---:|
| 256 recurring keys | 2.72 | 14.85 | 14.84 |
| Random without replacement | 2.05 | 1.33 | 1.75 |
| Alternating runs of both | 2.39 | 2.82 | 3.31 |
| 512 cold reads followed by recurring keys | 4.05 | 9.76 | 3.77 |

The last case deliberately breaks the prediction. Keep selection explicit until it can detect changes within a session cheaply.

## TCP SETs ready together

When one application already has several independent SETs for the same session,
send them together. Use one send for a contiguous buffer or writev for separate
frames. Flush a lone command immediately. Each SET still needs its own reply.
Avoid combining separate sessions or replaying a failed burst. The error check
shows that a later SET can succeed after an earlier command fails.

Build client.dylib as above. This test uses ordinary IPv4 loopback TCP with
TCP_NODELAY, no persistence and no shared mapping. Set BIN to test another server.

```sh
SEED=25 python3 bench/local/tcp_sets.py > /tmp/sets-a.jsonl
SEED=391 python3 bench/local/tcp_sets.py > /tmp/sets-b.jsonl
cat /tmp/sets-{a,b}.jsonl | python3 bench/local/tcp_sets.py report
```

One native event loop starts each burst with all frames ready. Serial waits for
each reply. Sockets sends one command per connection then polls for replies.
Pipeline sends one frame per syscall on one connection before reading.
Gather builds an iovec array and calls writev once. Packed sends the already
contiguous buffer once. Encoding and connection setup are outside the timer.
Each latency starts at common readiness and ends when the client validates
that command's +OK. The next burst waits for all replies. A second connection
checks the final value of every touched key.

M2 Pro, bcache 2a73bec, 16 randomized blocks, 16,384 resident keys, changing
8-byte values on 256 recurring keys, distinct keys within a burst. Latencies
are pooled microseconds and rates are medians across blocks.

| Ready | Method | p50 | p99 | SET/s |
|---:|---|---:|---:|---:|
| 1 | Serial | 17.54 | 51.29 | 52,085 |
| 16 | Sockets | 77.92 | 262.58 | 147,584 |
| 16 | Pipeline | 35.92 | 149.79 | 327,683 |
| 16 | Gather | 19.83 | 65.46 | 754,195 |
| 64 | Sockets | 341.96 | 927.92 | 146,252 |
| 64 | Pipeline | 128.58 | 513.21 | 386,243 |
| 64 | Gather | 27.33 | 80.46 | 2,103,987 |
| 64 | Packed | 26.79 | 78.21 | 2,199,391 |

Gather beat pipeline on p99 in all 16 blocks at both 16 and 64 ready writes.
At one ready write it won only nine blocks. This measures dispatch within one
application. It excludes waiting for a batch to form, independent client threads
and callback scheduling. Commands in a burst share scheduling delays.

## Optional direct SETs

This experiment changes the acknowledgement boundary. A successful direct SET
commits to a volatile shared log while the server sleeps. The main keyspace
catches up before the next server command or event-loop maintenance. There is
no server round trip or durability guarantee at commit. Use only with one live
server, one trusted producer and a fresh private mapping. Discard the mapping
if the server exits. The client cannot immediately detect a server crash.
Never retry a write whose outcome is unknown.

Use mapped(True), enable(2), the pipe transport and one producer in the existing
500 ms session. The extension adds 16,392 bytes to the direct-read mapping.
The server grants ownership only while parking an eligible DB-zero session
without expiry, memory limits, replication or persistence. The ordinary queue
and read-only mapping sizes still work. Keep the launcher and server matched.

* The producer stages one canonical SET of at most 120 bytes, then atomically
  advances the committed count in a generation-tagged word. A rejected attempt
  commits nothing. Use the queue for a supported command when the log fills
  or the grant closes. Stop on session expiry.
* Local GETs search at most 128 pending records newest first, compare exact keys
  and validate the generation and count. A miss can use the existing read table.
  An unstable snapshot falls back to the queue. Only the producer may use its
  mailbox. Concurrent observers in the test use read probes only.
* Before dispatch the server exchanges that same word for a draining marker.
  It validates the committed prefix, applies it in order through string_run,
  republishes the read table and closes the grant. An interrupted producer
  cannot hold a lock. The next eligible park creates a new generation.

Build the client as above. Optionally set PRIOR to the absolute path of an
08e8e4f server to compare against the previous binary. Otherwise all modes
use the current binary.

```sh
python3 bench/local/check_set.py
python3 bench/local/drain_set.py
SEED=831 python3 bench/local/direct_set.py > /tmp/bcache-direct-set.jsonl
python3 bench/local/direct_set.py report < /tmp/bcache-direct-set.jsonl
```

M2 Pro, eight randomized blocks against 08e8e4f, 16,384 resident keys and
changing eight-byte values over 256 recurring keys. Each SET is followed by a
verified same-key GET. The native timer excludes the requested sleep and frame
encoding, includes queue fallback and has roughly 42 ns resolution. Rates and
server CPU include session open, drain and close. Final values are checked
over TCP after timing. The baseline uses adaptive polling and direct reads.

| Workload | Mode | SET p50 | SET p99 | SET p99.9 | GET p99 |
|---|---|---:|---:|---:|---:|
| 4,096 pairs per block | Queue | 292 ns | 1,333 ns | 21,875 ns | 84 ns |
| 4,096 pairs per block | Direct | 83 ns | 209 ns | 49,959 ns | 125 ns |
| 224 pairs, 1 ms pause | Queue | 15.46 µs | 85.25 µs | 1,231 µs | 1.08 µs |
| 224 pairs, 1 ms pause | Direct | 0.46 µs | 2.04 µs | 246 µs | 1.00 µs |

Continuous throughput rose from 1.64 to 2.84 million verified pairs/s.
The 128-slot log moves infrequent refill stalls beyond p99. A 64-slot trial
had 14.96 µs continuous SET p99. Sparse p99.9 has only 1,792 samples per mode
and is sensitive to scheduling. Five 250 ms idle windows after a commit had
no measured server CPU increment.

The next TCP reader pays for pending writes. In 256 randomized rounds per
depth, a Python loopback GET took 51 µs median with an empty log and 74 µs
with 128 pending SETs. Unrelated local GETs can also scan the full log.
Keep this opt-in for sparse local writers. Mixed traffic, longer sessions and
server crash recovery need further work.

## Double-buffered SET experiment

Use this mode for sustained writes by one trusted local producer. It has
the same volatile acknowledgement and lifetime restrictions as direct SET.
The old mappings remain supported. A second bank and two control words add
16,400 bytes to the single log. The server's temporary drain area also grows
from 15 to 30 KiB. Local GETs may inspect up to 256 records.

The producer advances a committed tail across two 128-record banks. At 128
pending writes it claims the park and signals the pipe. Only the retained
owner PING can overlap another batch. The server applies records in order and
releases space every 16 published values. Readers check that a matching
record has not been reclaimed. The server checks a 100 µs time budget between
chunks. Other commands and timers freeze the tail and apply the whole remaining
prefix before dispatch. A full producer waits up to 100 µs for space before
falling back to the mailbox. No thread polls for new work while idle.

A competing TCP reader can pay for a whole drain. After two interrupted
grants the producer limits pending writes to one bank and stops proactive
wakes until the next session. This heuristic can also trigger on other events.
In three runs with a continuous TCP reader, median GET latency was 42–49 µs
with backoff and 42–46 µs with one bank. TCP p99 varied considerably and local
SET throughput was 6–10% lower with backoff. Prefer one bank for mixed traffic.

### Reproduce

Build the client above. For the original baseline, point SINGLE and PRIOR
at a release build of 40c45e8. If unset, all modes use the current server.
The bank mode suffix gives the wake threshold in records and the writer's
maximum full-log wait in nanoseconds.

```sh
BANK_MARK=128 BANK_WAIT=100000 python3 bench/local/check_set.py
python3 bench/local/mixed_set.py
(
  export MODES='queue direct bank128+100000' GAPS=0 BLOCKS=16 COUNT=32768 SEED=625
  SET_ONLY=1 python3 bench/local/direct_set.py > /tmp/bcache-sets.jsonl
  python3 bench/local/direct_set.py > /tmp/bcache-pairs.jsonl
)
python3 bench/local/direct_set.py report < /tmp/bcache-sets.jsonl
python3 bench/local/direct_set.py report < /tmp/bcache-pairs.jsonl
```

M2 Pro, 524,288 synchronous SETs per mode per workload, randomized mode
order, 256 recurring keys. Each SET-only block verifies final values via TCP.
The paired workload also checks every write immediately with a local GET.
Times include fallbacks. Rates include session setup and final drain. Timer
resolution is about 42 ns. GET columns are zero placeholders in SET-only mode.

| Workload | Mode | SET mean | SET p50 | SET p99 | SET p99.9 | Median iterations/s |
|---|---|---:|---:|---:|---:|---:|
| SET | Adaptive queue | 571 ns | 500 ns | 1,125 ns | 21.13 µs | 1,636,439 |
| SET | Single log | 325 ns | 83 ns | 1,417 ns | 46.25 µs | 3,176,811 |
| SET | Double log | 146 ns | 83 ns | 292 ns | 16.58 µs | 7,063,183 |
| SET then GET | Single log | 296 ns | 83 ns | 209 ns | 31.96 µs | 2,810,892 |
| SET then GET | Double log | 120 ns | 83 ns | 292 ns | 12.33 µs | 6,227,863 |

The double log beat single-log SET-only p99.9 in 16/16 blocks and adaptive
queue p99.9 in 11/16. Nine SETs fell back to the queue. Median client/server
CPU per SET fell from 308/186 ns to 141/125 ns. Paired GET p99 increased from
84 to 125 ns. Five 250 ms idle checks and a 200 ms pause after streaming
showed no measured server CPU increment. The stopped-server test checks both
banks, refusal at capacity, exact readback and recovery.

## Registered eight-byte values on Apple silicon

This optional mapping is for a trusted local cache with a small, recurring
set of names. A native caller holds an ID and an eight-byte value. One
16-byte atomic cell stores the value, a grant generation and the visibility
and ownership flags. The full mapping is 78,224 bytes including the queue.
It replaces the read mirror and both logs for this launcher.

Register up to 256 distinct binary names of 0–32 bytes before the first
session. Repeated names share an ID. IDs belong to one launcher mapping,
survive deletion of the named key and cannot be rebound to a different name.
Never persist IDs across processes. Use one producer, the inherited pipe and
a live server with the same restrictions as the volatile SET log. The test
uses mapped("cells"), enable(3) and one queue slot. The client can register
fixed-width names together or call register_name individually.

A successful registered_write atomically commits an eight-byte value to the
cell. A registered_read hit returns that snapshot. Zero from either operation
means use the ordinary queue for a supported command in a live session.
An unknown or expired session must be resolved first. The server exchanges
each cell to take back ownership before serving another command. It applies
the final changed values through the existing string path. TCP writes update
or retire matching cells, and ambiguous commands clear the table.

**This mode combines repeated SETs.** Intermediate values can be read locally
while the server sleeps. Only the last value per changed key reaches the
keyspace on each drain, in registration order. Per-command statistics,
access times and cross-key write history differ from the ordered log.
Use the ordered path when those matter. There is no persistence, automatic
reconnect or immediate detection of server failure.

### Measurement

Build the client above and run from the repository root. Set PRIOR to an
absolute path for the previous double-log binary (1d8765a), or omit it to
use both modes of the current server.

```sh
python3 bench/local/check_handles.py
SEED=844 BLOCKS=12 python3 bench/local/handles.py > /tmp/bcache-handles.jsonl
python3 bench/local/handles.py report < /tmp/bcache-handles.jsonl
SEED=844 BLOCKS=6 COUNT=1024 python3 bench/local/handles.py > /tmp/bcache-short.jsonl
python3 bench/local/handles.py report < /tmp/bcache-short.jsonl
python3 bench/local/handles.py mixed
```

One timer surrounds the entire synchronous native loop. Results are medians
of block means. This measures amortized cost, with no individual latency
percentiles. Both methods start with prepared input sequences, including
encoded commands for fallback. GETs verify the value on every iteration.
A separate TCP connection checks the final values after each block.
The inclusive column adds registration, opening, any explicit warmup and
closing the session, including the final server drain. It excludes server
startup, dataset loading, preparation of input sequences and final TCP
verification. Cold GETs start with an empty local table and resident server
keys. Read-only trials use adaptive queue polling. Write trials park immediately.

M2 Pro, 12 randomized blocks of 65,536 iterations per method. The server
starts with 16,384 resident keys. Each block selects random keys from 256
registered twelve-byte names and uses eight-byte values. Both methods use
the same native timing loop. All figures below are ns per iteration.

| Workload | Double log loop | Handle loop | Double log inclusive | Handles inclusive |
|---|---:|---:|---:|---:|
| Warm GET | 36.23 | 16.74 | 46.87 | 28.28 |
| Cold start GET | 38.68 | 18.51 | 40.70 | 21.71 |
| SET | 132.82 | 20.92 | 134.79 | 24.31 |
| SET then verified GET | 142.68 | 35.41 | 144.25 | 38.65 |

Every warm GET and SET block averaged below 30 ns inside the native loop.
Including setup, 9 of 12 warm GET blocks and 11 of 12 SET blocks did so.
Explicitly warming the table requires 256 separate queue operations in
Python. Cold start issues those misses from the native loop as needed.

Batch registration cost about 51–64 µs for 256 names. At 1,024 iterations,
including registration and opening and closing the session, SET averaged
247 ns and cold-start GET 320 ns. Keep names registered across repeated
accesses. A second TCP reader repeatedly interrupting the producer reduced
handle writes to 6.0 million/s in the mixed run. TCP tail latency varied
between runs. The dedicated-writer numbers do not predict mixed latency.

## Variable-length registered reads on Apple silicon

Use the same trusted launcher, registration, eligibility and session limits
as registered cells. Select `mapped("pool")` in the harness. Only eight-byte
values support direct writes in this mapping. The server publishes other values from eligible
plain SETs and fills cold entries on GET. Direct hits bypass server accounting.

`registered_bytes(handle, dst, capacity)` returns the length including zero
for an empty string. Only consume that many bytes. The copy can zero up to
15 additional bytes within capacity. On -1 discard the buffer and GET over TCP.
This covers expired or missing entries, short destinations and values over
4,096 bytes. Each record has a publication serial, location and length.
Readers snapshot the reference, copy atomic words, then check the reference
again. The server retires a reference before reusing its storage. Moves
only go left so an address cannot recur during a single publication.
A reader racing a change can miss. Serial exhaustion after 2^38 − 1
publications disables new pooled images until the server restarts.

The 209,296-byte mapping includes 128 KiB of payload touched on demand.
The previous circular pool used 209,312 bytes. Rebuild both ends together.
The server stores 256 six-byte spans in address order. A two-byte index
per key maps stable handles to spans. Including counters and a serial,
that takes 2,064 static bytes on Apple silicon before linker padding.
Direct writes can retire many records together. The server updates the
index once after draining the batch.
The pool holds one aligned copy per resident registered key. Replacements
reuse the same span when possible. Growing records use the first gap
that fits. Only if free space is fragmented does the server search for
a run with enough gaps and the fewest live bytes to shift. It scans at
most 256 entries per pass and moves at most 128 KiB. There is no background work.

If the aligned live values would exceed capacity, the incoming record stays
on the server and its old image is removed. GET can refill it when space
returns. This protects unrelated keys but can leave a late hot key uncached
while earlier cold keys remain resident. No access tracking is required.

After building the client above, run

```sh
python3 bench/local/check_values.py
BLOCKS=12 python3 bench/local/values.py > /tmp/bcache-values.jsonl
python3 bench/local/values.py report < /tmp/bcache-values.jsonl
python3 bench/local/values.py pressure
python3 bench/local/values.py churn
python3 bench/local/reuse.py
```

### Original reuse measurements on M2 Pro (e870ff7)

These runs compared the circular pool at 5ca8a70 with e870ff7. Use the same
`reuse.py` in both checkouts and each version's own server and client.
For each SEED_INDEX from 0 to 5, alternate which version runs first.
Run `reuse.py` then `SIZES="mixed 512 1024 256" BLOCKS=2 python3 bench/local/values.py`
in each checkout. Warm results use the same two seeds in six repetitions.
Each block times 32,768 random native reads in groups of 128, copies full
values and verifies bytes outside the timer. These are medians of block
means, excluding setup and fallback. The mixed dataset spans 17–1,011 bytes.

| Bytes | Keys | Circular ns | Reuse ns | Reuse block range ns |
|---|---:|---:|---:|---:|
| Mixed | 256 | 25.81 | 25.18 | 23.77–57.36 |
| 256 | 256 | 21.05 | 21.25 | 20.62–23.06 |
| 512 | 256 | 26.15 | 25.64 | 25.15–26.84 |
| 1,024 | 128 | 37.85 | 37.89 | 36.78–43.75 |

Each reuse trace has 8,192 operations on 256 names, about 95% random
reads and 5% TCP SETs. Output columns are workload, seed index, reads,
misses, ns/operation, median and p99 TCP SET ns, peak aligned live bytes.
The table sums misses across seeds and reports median block means for
the entire Python loop including validation, writes and TCP fallback.

| Workload | GETs | Circular misses | Reuse misses | Circular µs/op | Reuse µs/op |
|---|---:|---:|---:|---:|---:|
| Mixed lengths | 46,637 | 114 | 0 | 2.94 | 2.73 |
| Dense (mixed plus 256 bytes each) | 46,716 | 4,565 | 5 | 4.57 | 2.30 |
| Full (512 bytes, random writes) | 46,635 | 5,894 | 0 | 5.30 | 2.30 |
| Hot (512 bytes, writes to one key) | 46,635 | 8,984 | 0 | 6.72 | 2.51 |

All five dense misses occurred in the seed peaking at 132,288 bytes.
Using only first-fit gaps without compaction missed 1,992 dense reads.
The longer mixed churn check served all 186,779 GETs locally. At 256
keys of 1 KiB, pressure still exceeded capacity. Verified reads with TCP
fallback hit locally 49.79% of the time and averaged 9.09 µs at the median.

Write tails varied. Median block p99 TCP SET rose from 44 to 64 µs for
dense and 44 to 84 µs for hot, while full fell from 81 to 54 µs. The
number of TCP GETs also changes between versions. An isolated native
replay of just the SET sizes and IDs through update_cell (12 repetitions,
one-byte names, no sockets) measured dense publication p99 of 0.35 µs
for circular and 3.04 µs for reuse. Hot publication p99 was 0.17 µs
for both. Expect extra server work when records grow in a fragmented pool.

### Write tails with packed allocation records

On the same M2 Pro, compare e870ff7 with the packed version. Both use the
same client ABI, 128 KiB pool, admission rule and read path. Only the last
partial 16-byte word needs padding. Scanning adjacent spans avoids following
links during allocation. Inserting or removing a span can shift up to 255
private entries. No extra scheduling priority, worker or spin is used.

Set `BASE` to a checkout of e870ff7 containing a release build. From the
candidate checkout, with the client built as above, run

```sh
clang -O3 -I"$BASE" bench/local/publish.c -o /tmp/publish-base
clang -O3 -I. bench/local/publish.c -o /tmp/publish-new
python3 bench/local/reuse.py sizes dense > /tmp/bcache-sizes
/tmp/publish-base < /tmp/bcache-sizes > /tmp/base.ns
/tmp/publish-new < /tmp/bcache-sizes > /tmp/new.ns
BLOCKS=36 python3 bench/local/reuse.py compare "$BASE/bcache" ./bcache > /tmp/tails.jsonl
python3 bench/local/reuse.py report < /tmp/tails.jsonl
```

The native replay uses one-byte keys and the SET sizes from six seeds of
each trace. It times update_cell only, excluding preload, parsing the input
file, client work and sockets. Median p99 over 12 alternating runs, in ns.
The clock steps by about 42 ns, so small values have limited resolution.

| Trace | SETs per run | e870ff7 | Packed |
|---|---:|---:|---:|
| Mixed | 2,515 | 938 | 292 |
| Dense | 2,436 | 3,000 | 1,750 |
| Full | 2,517 | 208 | 84 |
| Hot | 2,517 | 188 | 42 |

The TCP comparison alternates release builds on the same seeded traces,
times each Python send through the complete acknowledgement, checks every
GET and reads all final values back from the server after the session.
Each row pools 36 blocks. Wins count paired blocks with lower candidate
p99. The final column estimates uncertainty in candidate minus baseline
p99 by resampling the 36 matched seed indices with replacement 3,000
times (seed 447, percentile interval). Times are µs.

| Trace | SETs/build | Base p99 | Packed p99 | Wins | Approx. 95% interval for change |
|---|---:|---:|---:|---:|---:|
| Mixed | 14,833 | 73.08 | 78.33 | 17 | −10.46 to +21.83 |
| Dense | 14,710 | 91.21 | 83.13 | 14 | −32.63 to +22.21 |
| Full | 14,741 | 134.79 | 93.38 | 21 | −107.42 to +14.33 |
| Hot | 14,741 | 87.58 | 57.50 | 21 | −45.50 to −4.21 |
| Combined | 59,025 | 98.25 | 79.58 | — | −42.21 to +0.21 |

These exploratory intervals describe the sampled blocks on one machine.
The hot trace showed the clearest TCP gain. Overall recovery remains
uncertain. For dense writes the median of individual block p99s actually
rose from 48.12 to 55.98 µs. Scheduling and socket costs are included.

Both servers missed nine times across 1,120,623 reads, all on dense traces.
The separate 186,779-read mixed churn check had no misses. Median warm
block means over 12 blocks of 32,768 native copies were 24.06 ns mixed,
20.79 ns at 256 bytes, 25.44 ns at 512 bytes and 37.17 ns at 1 KiB.

## Direct variable-length SETs on Apple silicon

Select `mapped("writer")` and `enable(3)` with a matching client and server.
The registered key rules apply, including the 500 ms service window, one
trusted live producer, database zero, and no expiry, replication, persistence
or memory limit. The bulk limit must permit at least 4,096 bytes. Do not
hand a live grant to another producer. Direct reads bypass server accounting.

`registered_set_bytes(handle, src, len)` accepts 0–4,096 binary bytes.
**One means a volatile local commit.** Readers can see it immediately.
The server takes the last value per changed key. Standalone TCP GET and
SET can bring their key forward before the remaining keys drain in
registration order. Intermediate writes, cross-key ordering
and per-command accounting are lost. There is no crash durability or
immediate server death detection. Discard the mapping if the server dies.

Zero means the attempt committed nothing. For a valid live session the
benchmark can request a new grant via `renew_bytes(handle)`, wait up to
200 µs and retry once. It uses TCP on a second refusal. Do not retry a
successful commit or a TCP write with an unknown outcome. Resolve a lost
session before proceeding. Use `registered_bytes` for reads as above.

### Space and coherence

The 344,464-byte mapping adds 132 KiB of staging to the existing 128 KiB
read pool, queue and registry. Eight-byte writes remain inline. A private
bitmap tracks 33 regions of 4 KiB, allocating runs of 64-byte blocks within
one region. The extra region leaves room for a replacement with 256 live
512-byte values. The producer stages a complete copy away from the current
value, then compares and exchanges the exact cell, including its grant.
It recycles the old allocation only after success. A reader copies atomic
words and checks both the source and the publication reference again.
Fragmentation can require renewal even when total free space looks sufficient.

The server revokes all grants first. It serializes complete commands in
the existing 30 KiB buffer. The selective drain below can leave unrelated
commits in staging for later requests, idle turns or a full barrier. A full
snapshot can exceed the normal 100 µs slice. Server-side space reuse
still applies. After drain, a value that cannot fit the read
mirror remains authoritative in the server and can require TCP to read.

Staging is touched once at attachment. In 200 alternating fresh mappings per
variant, median attachment rose from 36.33 to 57.60 µs. An early 512-byte
trial faulting on demand measured 4.08 µs SET p99.9. A separate capacity
trial limiting the client to 36 KiB measured 32.58 µs p99, versus 125 ns
with 132 KiB. Neither smaller capacity nor scheduling changes are exposed
as settings.

### Reproduce

Build the release server and client above. Run from the repository root.

```sh
python3 bench/local/check_binary.py
python3 bench/local/check_values.py
python3 bench/local/binary.py > /tmp/binary-set.jsonl
python3 bench/local/binary.py report < /tmp/binary-set.jsonl
python3 bench/local/binary.py interleave
BLOCKS=12 SIZES="64 mixed 512 1024 4096" python3 bench/local/values.py pending > /tmp/pending.jsonl
python3 bench/local/values.py report < /tmp/pending.jsonl
```

### Results on M2 Pro before selective drain (65e667a)

Twelve randomly ordered pairs per workload, 2,048 synchronous SETs per
block. Both modes use the same release server, mapping and native client,
with commands prepared before timing. TCP waits for a complete +OK.
Direct waits for the volatile commit and includes any renewal or fallback.
Every SET is immediately read back and checked outside its timer. A TCP
GET then forces the final drain. After closing, a separate readback checks
every final value. The combined columns include SET, immediate verified GET
and the final TCP GET amortized across the block. They exclude registration,
session setup, closing and the independent final check.

| Value | Keys | TCP SET p99 | Direct SET p99 | Direct p99.9 | Combined TCP ns/pair | Combined direct ns/pair |
|---|---:|---:|---:|---:|---:|---:|
| 64 B | 256 | 23.42 µs | 42 ns | 84 ns | 17,241 | 130 |
| Mixed 17–1,011 B | 256 | 24.92 µs | 84 ns | 125 ns | 17,711 | 153 |
| 512 B | 256 | 26.50 µs | 84 ns | 125 ns | 17,504 | 179 |
| Dense, mixed plus 256 B | 256 | 26.92 µs | 167 ns | 84.42 µs | 18,180 | 346 |
| 1 KiB | 128 | 60.58 µs | 84 ns | 125 ns | 17,589 | 195 |
| 4 KiB | 32 | 28.63 µs | 209 ns | 333 ns | 18,235 | 452 |

Percentiles pool individual writes. The clock advances in roughly 42 ns
steps. Combined costs are medians of block means. Across 147,456 direct
SETs, none fell back to TCP in this run. Dense resizes required 53 pipe
wakes. Their p99.9 exceeded TCP's 48.96 µs. A separate trial with this
capacity did fall back, so a caller must handle refusal.

The first subsequent TCP GET at 512 bytes cost 161.48 µs median after
direct writes versus 33.48 µs after TCP writes. In a separate Python test
with 12 paired blocks of 512 writes, including one verified TCP GET every
1, 16 or 64 writes, median time per write was 32.45, 3.51 and 1.70 µs
direct versus 44.91, 23.35 and 23.54 µs over TCP. The observer reads
between groups on the same caller thread. The isolated test gives no
guarantee about independently scheduled clients.

Warm native GETs copying pending values averaged 29.17 ns mixed and
29.67 ns at 512 bytes at the median of 12 blocks of 32,768 reads.
The corresponding server-published values measured 24.31 and 25.83 ns.
The slowest pending 512-byte block averaged 30.86 ns. Pending 1 KiB
and 4 KiB reads measured 42.84 and 129.26 ns at the median.

### Selective drain for competing TCP clients

Results in this section use 5f94a16, before incremental draining.

A complete uppercase RESP GET or SET in plain DB-zero mode needs only its
own key. Close ownership across all cells, apply that key first if dirty,
then run the ordinary TCP command. Even a SET applies its predecessor so
a failed overwrite cannot lose the committed value. Remove the record
from the pending list before a newer value can be published. Other
staged values stay readable and their storage stays pinned. Partial
frames, pipelines, other commands, maintenance, disconnect handling and
the next grant still require a full drain. A producer must still renew
after losing the grant. There is no new polling loop or mapping space.

When live spans end at the sum of their lengths, they fill the prefix
without gaps. Appending directly avoids a quadratic scan while rebuilding
the read pool. The existing gap search and compaction handle fragmentation.

Use the same native client as above. Point PRIOR at a release executable
from 65e667a and optionally MID at 63457ce for selective drain alone.

```sh
PRIOR=/path/to/previous BLOCKS=40 SIZES="mixed 512" python3 bench/local/drain_binary.py > /tmp/drain.txt
python3 bench/local/drain_binary.py report < /tmp/drain.txt
python3 bench/local/check_binary.py
```

M2 Pro, 40 randomized matched blocks per case. Preload 256 keys, warm
the TCP connection, then directly replace every key once. The clean
control starts with the same final values and skips direct replacements.
Time the complete first exchange, a GET of a different key, then DBSIZE
to force all remaining work. Verify every final value independently over
TCP. Each column reports its own median in µs, previous → current.

| First request | First | Second GET | DBSIZE | Whole sequence |
|---|---:|---:|---:|---:|
| Clean GET, 512 B | 107.75 → 103.96 | 103.52 → 103.40 | 103.56 → 103.33 | 317.46 → 311.17 |
| GET, 512 B | 211.81 → 109.90 | 104.06 → 108.12 | 103.81 → 188.27 | 424.69 → 409.71 |
| Miss, 512 B | 211.90 → 109.62 | 104.67 → 106.73 | 103.58 → 187.06 | 423.35 → 404.04 |
| SET, 512 B | 217.00 → 108.31 | 104.94 → 107.58 | 103.25 → 188.60 | 426.29 → 405.90 |
| GET, mixed | 209.25 → 122.17 | 108.92 → 110.60 | 104.77 → 182.56 | 425.17 → 415.04 |
| SET, mixed | 209.56 → 124.29 | 108.69 → 111.17 | 103.73 → 181.25 | 423.83 → 418.65 |

Selective drain alone moved most work to DBSIZE. For the 512-byte GET
sequence that intermediate build measured 110.69 µs first, 207.54 µs
at DBSIZE and 424.98 µs overall. The packed append reduced the remaining
cost. A workload starting with a pipeline still pays the full drain.

In a separate 40-block run (`MODES=eight SIZES=512`), one caller issued
a GET on each of eight TCP connections before collecting replies. Time
to all eight fell from 278.48 to 241.15 µs, faster in 39 pairs. Including
the extra GET and DBSIZE, time **rose from 489.67 to 542.04 µs**. Early
replies leave less opportunity to overlap the drain with network work.
A 60-block follow-up confirmed the slowdown through DBSIZE. Replacing
the bounded name scan with directory lookup and binary search did not
help (247.00 vs 235.96 µs for the group), so the simpler scan remains.

The current `binary.py` includes session close in combined pair costs and
interleaved timings. Its next GET column still measures just that exchange.
In 12 blocks of 2,048 native direct SET/readback pairs per size, the first
512-byte TCP GET fell from 165.46 to 55.44 µs. Cost per pair through
close fell from 191.03 to 177.88 ns. The caller and pacing differ from
the Python loop above. Compare inside each test only.

| Direct operation | Mixed, before → after | 512 B, before → after |
|---|---:|---:|
| Pending GET, ns | 30.38 → 30.16 | 31.04 → 31.13 |
| SET, ns | 41.93 → 41.75 | 47.07 → 47.41 |
| SET p99, ns | 84 → 84 | 84 → 84 |
| SET p99.9, ns | 166 → 125 | 125 → 166 |

GET and SET times are medians of block means. Pending GET used 12 blocks
of 32,768 checked copies per size. No direct SET required fallback in
the 49,152 writes per build. Timer granularity is about 42 ns. With a
TCP observer every 1, 16 or 64 writes, median µs per write through close
changed from 34.30 to 34.29, 3.89 to 3.72 and 1.82 to 1.83 respectively.
Grant renewal can still pay the outstanding drain.

### Incremental drain between requests

This section describes 4b9e14d, before adding progress on busy turns.

Only a closed writer snapshot with pending commits enables this path.
The event loop flushes ready replies and checks sockets without blocking.
An empty round applies up to 64 whole SETs within the existing 30 KiB
buffer, then checks sockets again. When the list empties the server
returns to its usual blocking wait. A quiet open grant stays open.
The shared layout is unchanged. There is no background thread or timer.

A client copying a staged value can race its migration. On seeing a
server reference replace a staged reference, the client checks that the
session is live and copies again from the new reference, including the
usual bounds and revision checks. This retry cannot repeat because the
second source is already in the server pool. Other conflicts can still
return a miss. Rebuild the benchmark client to get this behavior.

Batch size matters. In exploratory M2 Pro runs with 256 pending keys,
8 records per slice left the median 512-byte GET → GET → DBSIZE sequence
at 346 µs versus 282 µs with the byte limit alone. For 64-byte values,
the byte limit alone allowed all keys in one slice and took 344 µs versus
288 µs with a 32-record cap. A follow-up comparing 48, 64 and 96 records
favored 64 for mixed values (310, 290 and 305 µs respectively). The cap
is internal. A socket becoming ready during one slice can still wait
for that slice. Continuous traffic can defer work to a full barrier.

Build a release server and native client as above. Use the release
server at 5f94a16 as PRIOR. For direct operation comparisons run the
last three commands on each revision with its own client and server.

```sh
python3 bench/local/check_idle.py
python3 bench/local/check_binary.py
PRIOR=/path/to/previous BLOCKS=40 SIZES="512 mixed" python3 bench/local/drain_binary.py > /tmp/incremental.txt
python3 bench/local/drain_binary.py report < /tmp/incremental.txt
BLOCKS=12 SIZES="mixed 512" python3 bench/local/values.py pending | python3 bench/local/values.py report
BLOCKS=12 SIZES="mixed 512" python3 bench/local/binary.py | python3 bench/local/binary.py report
python3 bench/local/binary.py interleave
```

Final M2 Pro comparison, 40 randomized matched blocks per case, same
workload as the selective drain section. Each column is a separate median
in µs, 5f94a16 → incremental. The eight-connection case sends all eight
GETs before collecting any replies. Each sequence ends with a different
GET and DBSIZE, then checks all values outside timing.

| First exchange | First or group | Next GET | DBSIZE | Whole sequence |
|---|---:|---:|---:|---:|
| Clean GET, 512 B | 105.29 → 105.29 | 101.67 → 101.94 | 101.88 → 101.42 | 310.33 → 309.29 |
| GET, 512 B | 108.71 → 103.21 | 105.94 → 90.83 | 184.33 → 91.10 | 398.65 → 285.35 |
| SET, 512 B | 105.56 → 108.15 | 103.38 → 83.73 | 182.27 → 93.31 | 392.15 → 285.65 |
| Eight GETs, 512 B | 231.23 → 235.58 | 115.48 → 110.04 | 178.98 → 102.17 | 529.31 → 448.19 |
| GET, mixed | 117.25 → 110.02 | 108.29 → 88.12 | 178.98 → 92.98 | 403.52 → 292.56 |
| Eight GETs, mixed | 228.85 → 230.67 | 114.23 → 112.23 | 173.31 → 105.62 | 518.23 → 449.83 |

The 512-byte eight-reply group slowed slightly, including p95 from 254
to 260 µs. The whole sequence improved in 39 of 40 pairs. The server
still applies every pending record. Network and scheduling overlap vary
with the host, so timings below the clean control are workload specific.

Four alternating 12-block runs per build, with 32,768 checked pending
reads per block, gave median block means of 30.31 → 29.18 ns mixed and
30.93 → 31.30 ns for 512 bytes. Twelve blocks of 2,048 direct writes
per size gave 41.32 → 41.04 ns mixed and 46.93 → 47.58 ns at 512 bytes.
SET p99 and p99.9 stayed at 84 and 125 ns with no fallback. With a TCP
observer every 1, 16 or 64 writes, median µs per write through close
changed from 32.54 to 32.91, 3.32 to 3.22 and 1.71 to 1.55.

The idle check inspects external references without issuing more commands.
The parent retained 255 staged values 5 ms after one TCP GET. This build
retained zero and reported zero additional server CPU time over each of
ten 200 ms idle windows at 64 and 512 bytes. This measures sleep after
the drain and excludes CPU consumed doing the work.

### Draining under continuous TCP traffic

Once an eligible standalone GET or SET closes the writer grant, apply
one pending record per eligible request until the snapshot empties. Use
the name directory and binary search the remaining sorted handles. If
the target is pending, move it to the front while preserving the order
of the others. Otherwise apply the oldest remaining registration. Every
request reduces the backlog, even for an unregistered or oversized name.
With N committed keys this takes at most N eligible requests (N ≤ 256).
The bound counts requests across all clients. It gives no wall-clock
deadline. Quiet turns still take larger slices and barriers still finish
whatever remains. No additional mapping, thread or runtime setting.

One record limits the extra synchronous work for an unrelated request.
In a preliminary 24-block mixed trial, a directory-only change still
left work in 15 blocks at the observer's 16th reply. One record left
work in one block and two or four left none. Larger batches did not
consistently improve latency. This trial used a synchronous observer
that delayed other replies on its worker. The final benchmark below
gives the probe its own socket and receiver.

On Apple silicon, rebuild the native client and release server as above.
Set PRIOR to a release executable from 4b9e14d. The C check calls frame
selection directly to exclude idle and timer help. It checks dependency
order, one complete record per turn, no repeats and an empty final drain.

```sh
clang -O2 -Wall -Werror -I. bench/local/check_busy.c -o /tmp/check_busy
/tmp/check_busy
PRIOR=/path/to/previous MODES="get mix set" python3 bench/local/busy.py > /tmp/busy-a
PRIOR=/path/to/previous MODES="set get mix" python3 bench/local/busy.py > /tmp/busy-b
cat /tmp/busy-a /tmp/busy-b | python3 bench/local/busy.py report
```

M2 Pro, two runs of 40 matched blocks per workload, randomized build
order. Each block starts with 256 direct 512-byte replacements. Eight
native workers each issue 128 standalone commands across 32 dedicated TCP
connections, one outstanding per connection, on one unrelated key per
worker. Mixed uses four GET and four SET workers. Workers collect replies
in socket order. These are client-observed timings including scheduling.
The first worker samples external staging references after its own 1st,
4th, 8th and 16th replies, then sends DBSIZE on the probe connection.
The counts can change during sampling. They measure migration out of
staging, not completion of server accounting. Every response and all final
values are checked. Gaps between requests can still allow idle turns.

| TCP load | Median remaining at 16 | Empty at 16, blocks | DBSIZE µs | Whole block µs | TCP p99 µs |
|---|---:|---:|---:|---:|---:|
| GET | 193 → 0 | 15 → 77 of 80 | 1769 → 1774 | 7294 → 7310 | 2224 → 2147 |
| Mixed | 146 → 0 | 13 → 78 of 80 | 1763 → 1728 | 7331 → 7319 | 2525 → 2427 |
| SET | 201 → 0 | 10 → 80 of 80 | 1785 → 1755 | 7308 → 7298 | 2336 → 2333 |

DBSIZE and whole-block times are medians. TCP p99 pools 81,920 operations
per workload per build. Mixed p99 improved in the first run and worsened
in the second. Whole-block medians moved less than 0.3%. The repeatable
gain is bounded backlog. A reliable tail or throughput gain remains unproven.

In separate 12-block checks, pending direct GET means at the median block
were 27.77 → 27.70 ns mixed and 29.67 → 30.32 ns at 512 bytes. Direct SET
means were 41.51 → 41.23 and 46.53 → 46.42 ns respectively. SET p99 and
p99.9 stayed at 84 and 125 ns. No fallback in 49,152 direct writes per
build. Idle CPU after draining measured zero additional server CPU time
over 200 ms each at 64 and 512 bytes.

### TCP tail latency at fixed application concurrency

Use this only when several independent commands are already ready and can
share a session. Flush a lone command immediately. Keep transactions,
authentication, database selection, blocking operations and distinct
client state on their own connections. The benchmark has pre-encoded
commands, knows the expected replies and aborts on short writes. It is
a dispatch experiment, not a general-purpose client. Never blindly retry
a batch after losing its acknowledgement.

On the registered byte-pool and writer paths a complete pipeline of
uppercase RESP GET and plain SET frames can keep unrelated entries.
The server drains the writer before dispatch as before. It checks all
frame boundaries and retires each SET target before execution. Affected
reads can miss until a standalone GET refills them. Partial frames,
unsupported commands and reads exceeding 65,536 input bytes still revoke
the mirror. TCP can split a send anywhere. Direct writes still require
renewal after a competing request closes the grant.

Rebuild the native client and server as above. Set PRIOR to a release
server at f4f0b22. Run from the repository root on Apple silicon.

```sh
python3 bench/local/check_pipeline.py
PRIOR=/path/to/previous BLOCKS=20 COUNT=2048 DEPTHS="1 8 16 32" MODES="get mix set" python3 bench/local/window.py > /tmp/window.jsonl
python3 bench/local/window.py report < /tmp/window.jsonl
```

Eight native workers each keep 32 logical operations in circulation.
Depth 1 uses 256 TCP connections, depth 32 uses eight. Each worker
cycles over its own 32 keys, with changing eight-byte values. Mixed
traces randomly choose GET or SET with equal probability. Each block
starts with 256 unrelated pending 512-byte direct writes. The timer
starts at worker release for the first 32 requests. Thereafter each
validated reply makes its replacement ready. Time includes waiting
for other replies in the group, sending the next group and checking
responses in connection order. Setup, encoding, session close and
independent final readback are outside timing. No artificial delay
is added to collect a group.

M2 Pro, 20 randomized matched blocks per case. Each p99 pools 327,680
operations. Rates use median block time. Depth 32 beat depth 1 on
per-block p99 in all 60 comparisons on this build.

| Load | Depth 1 p99 | Depth 8 | Depth 16 | Depth 32 | Million ops/s, 1 → 32 |
|---|---:|---:|---:|---:|---:|
| GET | 2320 µs | 571 µs | 214 µs | 184 µs | 0.165 → 3.383 |
| Mixed | 2322 µs | 353 µs | 221 µs | 183 µs | 0.162 → 3.251 |
| SET | 2306 µs | 356 µs | 213 µs | 186 µs | 0.164 → 3.204 |

The speedup comes from grouping. For mixed depth 32, f4f0b22 already
delivered 181 µs p99 and 3.456 million ops/s. Its pipeline revoked all
256 unrelated direct entries. This build retained all 15,360 checked
entries across the 60 depth-32 blocks. Mixed server CPU rose from 283
to 301 ns/op and throughput fell about 6% at that depth. At depth 1
mixed p99 was 2355 → 2322 µs. An eight-block repeat measured 2282 → 189
µs comparing depths 1 and 32 on this build.

Exploratory server trials on the previous busy workload found no reliable
win for independent connections. Median block p99 at 256 connections was
2182 µs with the existing reply queue, 2245 µs sending immediately and
2181 µs capping groups at 64. Four parallel writers improved the ordered
reader test by 11% but worsened a readiness-based reader test by 8%.
Neither trial changed the shipped scheduler.

Separate direct checks used 12 blocks per size. Pending GET median block
means were 27.69 → 27.77 ns mixed and 29.79 → 29.79 ns for 512 bytes.
Direct SET means were 42.05 → 41.24 and 46.29 → 46.71 ns respectively.
SET p99 stayed at 84 ns. These measure an open grant. The pipeline check
also exercises overlapping reads, binary values, late invalid frames
and successful direct SET after renewal.

### Independent TCP clients

Run from the repository root after building the release server and the
macOS client library above. Allow at least 520 open descriptors for 256
sockets plus timers and control connections.

```sh
python3 bench/local/check_independent.py
BLOCKS=10 python3 bench/local/independent.py > independent.jsonl
python3 bench/local/independent.py --summary < independent.jsonl
RATES=250 COMPARE_TIMERS=1 BLOCKS=5 python3 bench/local/independent.py > timers.jsonl
python3 bench/local/independent.py --summary < timers.jsonl
```

Each of 256 blocking threads owns a persistent loopback connection and
one distinct 12-byte key. It alternates GET and SET with changing 8-byte
values, checking each reply before sending again. A control connection
initializes and verifies every key individually outside timing. The
server runs without a shared mapping. Each randomized block replays
the same 128 requests per client under each schedule.

- Closed loop starts all clients together. Each validated reply releases
  the next operation immediately.
- Periodic clients start together or choose one independent uniform
  offset within the first period. Subsequent deadlines stay fixed.
  Choose offsets only for jobs free to select their phase. Delaying an
  already due request would add queueing.
- Total latency starts at release and includes missed deadlines, wake-up,
  dispatch and reply validation. Dispatch measures the portion before
  send. No warm-up samples or overdue operations are removed. Throughput
  uses the longer of the scheduled window and time to final completion.
- The default uses one-shot kqueue timers with NOTE_CRITICAL to minimize
  coalescing. COMPARE_TIMERS=1 also runs mach_wait_until. Precise wake-ups
  can cost energy. CPU per operation includes thread coordination in the
  client. Idle clients do not spin.

Local M2 Pro results at 97c3d51, 10 blocks, 327,680 operations per
schedule. Arrows compare aligned to randomized starts with the same
precise timer. CPU columns give median block CPU time per operation.

| Offered ops/s | Median block p99 µs | Pooled p99 µs | Server µs/op | Client µs/op |
| ---: | ---: | ---: | ---: | ---: |
| 25,600 | 6655 → 122 | 6737 → 122 | 10.02 → 8.17 | 40.51 → 21.54 |
| 64,000 | 3543 → 177 | 3670 → 220 | 6.41 → 8.49 | 33.03 → 27.79 |
| 102,400 | 2272 → 380 | 4497 → 4939 | 6.35 → 7.92 | 33.88 → 34.70 |
| 128,000 | 2475 → 6820 | 9207 → 16009 | 6.34 → 7.17 | 32.85 → 32.67 |

Median delivered rates matched offered rates to 0.1 kops/s through
102,400. At 128,000 they were 127.9 and 127.7 kops/s. Closed loop
reached 155.4 kops/s with pooled p99 of 2598 µs. That workload has
no periodic releases to spread. At 256 active clients the throughput
alone implies roughly 1.65 ms per cycle in steady state.

At 64,000 ops/s the separate five-block timer comparison gave pooled
p99 of 7747 → 6550 µs with mach_wait_until and 3931 → 2007 µs with
precise timers. Client scheduling and occasional stalls matter even
on loopback. Use the pooled results when assessing a latency target.

A longer repeat with `RATES="100 250" ROUNDS=256 BLOCKS=5` gave
6862 → 134 µs pooled p99 at 25,600 ops/s and 3586 → 1124 µs at
64,000. The lower rate reproduced most reliably. These are schedule
effects for periodic clients. Keep already-ready work immediate.
Exploratory limits on kqueue batch size and changes to reply order
did not consistently improve saturated clients, so the server is unchanged.

### Kernel calls at saturation

After rebuilding the client library, run the closed-loop case alone.
This keeps one request outstanding on each socket. The example uses
65,536 checked requests per block at each concurrency.

```sh
python3 bench/local/check_independent.py
for c in 16 32 64 128 256; do
  CLIENTS=$c BLOCKS=6 ROUNDS=$((65536/c)) RATES="" python3 bench/local/independent.py
done > saturation.jsonl
python3 bench/local/independent.py --summary < saturation.jsonl
```

The driver samples the server's PROC_PIDTASKINFO counters before worker
submission and after all callers finish. Summary columns show median
block Unix calls, Mach calls and context switches per completed request.
These are process totals including background work during the interval.
A syscall count does not measure time in the kernel or identify the call.
Older traces show a dash for missing counters.

M2 Pro loopback, c64ea39 server, six blocks per row. Rates and calls
are medians across blocks. P99 pools all 393,216 requests per row.

| Active connections | kops/s | Pooled p99 µs | Unix calls/op |
| ---: | ---: | ---: | ---: |
| 16 | 136.9 | 161 | 2.252 |
| 32 | 143.8 | 320 | 2.112 |
| 64 | 149.1 | 654 | 2.053 |
| 128 | 151.2 | 1288 | 2.038 |
| 256 | 155.0 | 2629 | 2.030 |


Four blocks in descending order reproduced the trend. At 64 clients,
147.5 kops/s and 607 µs compared with 155.3 kops/s and 2680 µs at
256 clients. This changes the population generating work. Limiting a
pool when 256 callers are ready could move the wait into the application.
Include that wait when measuring end-to-end latency.

Exploratory builds on the same Mac tested whether skipping readiness
checks helped. Six randomized blocks per case, 256 clients × 192
commands each. The reference here uses the same experimental binary
with speculation disabled.

| Server path | Unix calls/op | kops/s | Pooled p99 µs |
| --- | ---: | ---: | ---: |
| Normal kqueue | 2.059 | 156 | 2488 |
| Try active sockets directly for up to two rounds in three | 2.420 | 156 | 2637 |
| Try up to four rounds in five | 2.457 | 158 | 2498 |
| Add one SO_NWRITE query before each read | 3.050 | 158 | 2713 |

The normal path already shares readiness checks across clients. The
speculative scans attempted reads before some clients had sent their
next command. A poll-based prototype also missed the shutdown timeout.
None of those server changes were retained.

Raising client SO_RCVLOWAT to five bytes initially looked promising.
In an eight-block repeat of 256 × 256 commands, median block p99 fell
from 2584 to 2081 µs, but pooled p99 rose from 2594 to 3226 µs and
throughput fell from 156 to 144 kops/s. Client CPU fell from 19.30 to
11.56 µs/op. This harness knows the minimum reply length. General
clients cannot assume a five-byte minimum for every response.

A separate six-block comparison combined send or write with recv
(with or without MSG_WAITALL) or read, looping for short replies.
All six combinations landed between 2571 and 2621 µs pooled p99.

### Overlap TCP replies with command execution on macOS

This experiment tests whether parallel writes help after controlling for
*when* the server starts replying. Only the benchmark binary uses the
patch. Use a clean disposable checkout with the release server and client
library built as above. Keep the patched binary private to this loopback
test with persistence disabled. It changes reply timing and has not been
qualified for fork, replication, slow readers, or arbitrary commands.

```sh
git apply --check bench/local/parallel.patch
git apply bench/local/parallel.patch
blood --frozen build --release bcache.main -o bcache-writer
git apply -R bench/local/parallel.patch
python3 bench/local/check_independent.py
python3 bench/local/parallel.py > parallel.jsonl
PAUSE=0 python3 bench/local/parallel.py > continuous.jsonl
cat parallel.jsonl continuous.jsonl | python3 bench/local/parallel.py --summary
```

Each randomized block starts fresh servers for three cases. The release
server normally waits until the end of a round to send short replies.
For rounds with at least 32 slots, the patched server copies up to 512
eligible plain replies of at most 128 bytes each into a fixed array
(70 KiB). Every 16 replies it either writes inline (serial) or submits
the same writes to one serial dispatch queue (async). The main thread
continues executing commands, waits for submitted writes at the end of
the round and handles incomplete groups itself. Only the main thread
touches cache state. Each socket still carries one outstanding command.
The grouping is across connections and saves no socket writes.

Ten blocks per mode, 256 independent clients × 256 alternating GET/SET
commands, 655,360 measured requests per mode. Each block checks every
reply and reads back every key. After a 150 ms pause, the driver samples
one second of server CPU with the connections still open. Latency pools
all samples. Rates and CPU per operation are medians across blocks.
PAUSE=0 skips the idle measurement between runs. The two sweeps ran
sequentially on an M2 Pro. Keep them separate since machine conditions
and time between trials can affect the result.

| Schedule | Mode | kops/s | Server µs/op | Pooled p99 µs | Pooled p99.9 µs |
| --- | --- | ---: | ---: | ---: | ---: |
| Paused | Release | 148.2 | 6.26 | 4886 | 5639 |
| Paused | Serial | 150.0 | 6.21 | 4939 | 6883 |
| Paused | Async | 152.5 | 7.39 | 5131 | 7619 |
| Back-to-back | Release | 156.3 | 6.17 | 2559 | 3041 |
| Back-to-back | Serial | 157.2 | 6.16 | 2948 | 4655 |
| Back-to-back | Async | 159.6 | 7.38 | 2030 | 4671 |

Async beat the release on block p99 in nine of ten back-to-back blocks
and four of ten paused blocks. All 30 idle samples recorded zero
additional server CPU time at the measurement resolution. The async
writer saved about 21% on back-to-back p99, but cost 20% more server
CPU per operation and regressed p99.9 by 54%. Keep the normal scheduler.

An earlier exploratory build also prefetched input from later sockets
while the executor processed earlier ones. One reader with two write
queues delivered 159 kops/s and 2095 µs pooled p99 at 7.91 µs server
CPU/op over ten back-to-back blocks. The extra reader complicates
ownership of partial input and disconnected sockets. Only the smaller
write experiment is retained here.

### Removing the end-of-round write barrier

The macOS loopback experiment below is an alternative to parallel.patch.
Start with the same release server, client library and bcache-writer
binary as above, with parallel.patch reversed. Keep this binary isolated
from real clients and persistence.

```sh
git apply --check bench/local/barrier.patch
git apply bench/local/barrier.patch
blood --frozen build --release bcache.main -o bcache-barrier
git apply -R bench/local/barrier.patch
clang -O2 -Wall -Werror bench/local/check_barrier.c -o /tmp/bcache-check-barrier
/tmp/bcache-check-barrier
python3 bench/local/check_reuse.py
BLOCKS=12 PAUSE=0 python3 bench/local/parallel.py --barrier > active.jsonl
BLOCKS=4 python3 bench/local/parallel.py --barrier > paused.jsonl
BLOCKS=12 PAUSE=0 python3 bench/local/parallel.py --repeat > repeat.jsonl
python3 bench/local/parallel.py --summary < repeat.jsonl
cat active.jsonl paused.jsonl | python3 bench/local/parallel.py --summary
```

Each connection slot owns one copied short reply. The executor submits
a group without waiting for the entire group to finish. It takes back
an individual slot before processing another request on it, sending
other output, or closing the descriptor. A worker copies its next link
before publishing completion, allowing immediate reuse of that record.
Only a worker that sees a waiting executor signals the semaphore.
Short writes post a one-shot kqueue event tagged with the connection
ID. The executor returns just the remaining suffix to ordinary output
handling. Successful writes need no completion wake-up.

The normal release is base. Async is the previous round barrier.
Slot16 and slot32 use one writer queue with groups of 16 or 32 distinct
connections. Assist32 delegates at most one full group at a time and
writes other groups inline. Each connection has at most one outstanding
command. All cases validate replies and read back the final values.

M2 Pro loopback, 256 clients, one outstanding request each. The active
sweep used 12 randomized blocks per mode (786,432 operations each).
Medians for throughput and CPU, pooled percentiles for latency.

| Mode | kops/s | Server µs/op | p99 µs | p99.9 µs |
| --- | ---: | ---: | ---: | ---: |
| Base | 155.0 | 6.17 | 2609 | 4017 |
| Async | 159.9 | 7.47 | 1976 | 4626 |
| Slot16 | 156.2 | 7.40 | 1999 | 5616 |
| Slot32 | 155.0 | 7.45 | 1996 | 4370 |
| Assist32 | 155.5 | 7.62 | 1980 | 3645 |

During four paused blocks per mode all 20 one-second idle samples
recorded zero additional server CPU time at measurement resolution.
Pooled p99.9 was 6726 µs for base, 7074 for async and 7223 for assist32.

A second active sweep used fresh traces and a new order for the three
finalists. Assist32 reached 155.8 kops/s against 159.7 for async and
156.6 for base. Pooled p99.9 was 3845, 4001 and 3332 µs respectively.
Assist32 beat async on block p99.9 in just 13 of 24 paired blocks across
both sweeps. The global wait was removable, but removing it did not
reliably improve the throughput and tail together.

The prototype reserves 160 KiB for 1024 reply records on arm64, plus
dispatch resources. Larger slot indices and replies over 128 bytes
use ordinary output. Successful write accounting can lag until the next
slot access. A busy slot can still stall the executor. The experiment
aborts on broken ownership invariants or failed wake registration.
Use only with the test workload. Full backpressure, process shutdown,
fork, replication, TLS and persistence remain unqualified.
