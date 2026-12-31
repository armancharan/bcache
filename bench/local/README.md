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
