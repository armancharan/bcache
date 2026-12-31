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

The launcher in this revision allocates an extra 256 KiB for 2,048 pairs of 64-byte entries. The server is the sole writer. A short GET hit or plain SET publishes a key and its full bulk reply before acknowledging the caller. A large replacement clears the entry. Clients check the full key, copy atomic words between matching even sequence numbers and check the epoch and session deadline. The server revokes all entries before ordinary socket commands except an exact, standalone RESP PING or small GET in the eligible mode. Pipelines and partial frames revoke conservatively. The old mapping still works without this feature.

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

## Other connections

The traffic test starts each session cold and issues one unrelated command per 64 local reads. Each row uses 4,096 local GETs across 256 keys. These percentages measure local hits, independent of CPU scheduling.

| Interleaved command | Revoke on every socket command | Preserve standalone reads |
|---|---:|---:|
| None | 75.46% | 75.46% |
| TCP PING | 11.47% | 75.54% |
| TCP GET | 11.30% | 75.54% |
| TCP SET | 11.23% | 11.23% |
| Queued SET | 75.42% | 75.42% |

The lookup still compares the full key. A read prefix followed by a write must invalidate before acknowledging that write. The tests include a pipelined SET and a split SET with a RESP frame for its value.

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
