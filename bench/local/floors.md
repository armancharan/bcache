# Registered reads and TCP controls

For newer single-call results see [scalar session validation](session.md).

## When a caller already has multiple keys

The experimental client function `registered_read_many(ids, out, count)`
takes 1–256 registered handles and writes one eight-byte word per handle.
The caller keeps the same trusted mapping and burst open throughout,
supplies separate buffers and discards **all** output on failure. A miss
can leave a partial copy. Fall back to the ordinary interface if needed.

It checks active state before copying, takes a separate atomic snapshot
of each cell in order, and checks session liveness including the deadline
after copying. Only inline, present values qualify. A concurrent change
can be visible partway through a group, even for a repeated key.
Use the server for atomic MGET semantics. Don't delay a single read to
assemble a batch. There is no extra mapping, idle thread or new server
path. Direct hits continue to bypass server read accounting.

## Measurements

[Samples](floors.csv) are elapsed nanoseconds for 65,536 operations per
row. Each of 15 blocks uses a fresh server, 256 warm registered keys
with pending eight-byte values and a seeded random trace shared by
all variants in shuffled order. The native timer includes checking
each read. It excludes attachment, registration, filling, closing,
misses and contention. The figures are medians of block means in ns/key.
Multiply by group size for time per call. These are throughput costs.

Width −2 repeats only the live session check. Width −1 reads and verifies
the atomic cells directly, without checking liveness per operation. This
control is unsafe for use as a client. Neither control is a theoretical
lower bound. Instructions overlap, so the costs need not add. Width 0
uses the existing scalar reader, and positive widths use the new helper.

| Platform | Live | Cell | Scalar | 1 | 4 | 16 | 64 | 256 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| macOS ARM64 | 15.81 | 0.72 | 16.06 | 16.16 | 4.68 | 1.69 | 1.11 | 1.04 |
| Linux ARM64 | 18.29 | 2.39 | 19.81 | 20.32 | 6.92 | 3.93 | 3.14 | 2.85 |
| Linux x86-64 inline | 25.24 | 2.99 | 31.00 | 32.06 | 9.04 | 4.43 | 3.80 | 3.59 |
| Linux x86-64 dispatch | 25.28 | 1.90 | 26.11 | 27.71 | 7.54 | 3.41 | 2.43 | 2.27 |

## Separate TCP experiment

On ARM Linux the loopback [trace](tcp-floor.csv) used one connection,
one request outstanding, seven randomized blocks of 16,384 requests
per case, default scheduling, 16,384 resident keys and 256 active keys.
Each command and reply was prepared outside the timed loop. The client
checked every reply and verified final state on real servers. Replay
only reads fixed-size frames and sends precomputed replies. It skips
parsing, polling and storage, so it cannot serve arbitrary requests.

| Median block mean, µs per request | GET | SET |
| --- | ---: | ---: |
| Redis 8.12.2 | 35.96 | 36.41 |
| bcache | 35.17 | 35.76 |
| Replay | 31.02 | 31.49 |

Replay still took about 86% of Redis time here. This estimates how much
work is common to these synchronous exchanges on this VM. It cannot
predict saturation throughput, physical network latency or an absolute
limit. Compare the two TCP servers to each other, separately from local
registered reads.

## Reproduce

Use a disposable checkout, Blood 0.0.19 and Python 3 with assertions on.
The M2 Pro hosted both macOS and a 10-vCPU LinuxKit ARM64 guest. The
Linux build uses the experimental local transport patch. The TCP run
uses that same binary without attaching shared memory.

```sh
# Linux ARM64 only
git apply bench/linux/local-arm64.patch
export BLOOD_CC=clang-19
# On macOS instead start with the unpatched tree and use LLVM 21 for Blood.
blood check .
blood --frozen build --release bcache.main -o bcache
export BIN=./bcache PYTHONPATH=bench/local
clang-19 -O3 -Wall -Werror -pthread -I. bench/linux/check_cells.c -o check
./check
clang-19 -O3 -Wall -Werror -I. -shared -fPIC bench/local/floor.c -o bench/local/client.dylib
# Use Apple clang and -dynamiclib in place of clang-19 and -shared -fPIC on macOS.
python3 bench/local/check_handles.py
python3 bench/local/floor.py
# Linux only, with redis-server on PATH
clang-19 -O3 -Wall -Werror -shared -fPIC bench/linux/point.c -o point.so
PLACEMENT=default POINT_COUNT=16384 BLOCKS=7 python3 bench/linux/point.py
```

[Native x86-64 run](https://github.com/armancharan/bcache/actions/runs/53047419408)
on an AMD EPYC 9V74 used Clang 19 with `-mcx16` for server and client
as in [x86.sh](../linux/x86.sh). The inline client used Clang's built-in
atomic load. The dispatch client also used `-DBC_DISPATCH_LOAD -latomic`
to let GNU libatomic select the load at runtime. These configurations ran
in sequence, so compare each group size against its own scalar baseline.
The additional TCP invalidation checks in f2b80be ran on both ARM hosts
after this native run was launched.

At width 64 the dispatch client took 156 ns for the whole group, or
10.7 times the throughput of separate registered reads in that build.
At width one the helper took 27.71 ns versus 26.11 ns scalar. Keep using
the scalar path for independent calls. No cross-product speedup follows
from this comparison.
