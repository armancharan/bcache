# Direct SETs on a server-owned Linux mapping

This experiment extends the [read-only prototype](lifetime.md) with one
trusted producer. The server owns the file and authorizes writes. A
producer requests access in shared memory and sends an inline PING. An
eligible server grants access to the registered cells without a fixed
deadline. The next competing request closes the grant. The server applies
the final committed value of each changed key in registration order before
serving the request. This uses the existing full drain for eight-byte
records. Opening and closing a grant visits every registered key.

## What counts as a SET

A 16-byte atomic compare-and-exchange replaces the eight-byte value,
generation and flags together. A plain store could race revocation and
overwrite a newer TCP value. The fresh variant reads the current cell
before each commit. The hint variant snapshots up to 256 cells at grant
time and remembers its last successful image per key. The full comparison
still has to succeed. The extra thread-local array is 4 KiB, plus an
eight-byte mapping identifier. The experimental binary includes it for
both variants. The request word fits in the tested mapping's tail padding.

Return 1 means published to volatile shared memory. A local reader can
observe the new value immediately. Repeated writes to a key coalesce,
so intermediate values, history across keys, statistics and per-command
side effects are not preserved. Return 0 means this call did not commit.
The client may need to obtain another grant or use the ordinary interface.
Return −1 means the ownership check failed after publication. The outcome
is unknown and must not be retried blindly.

The server never waits for the writer to release a lock. If the writer
dies after committing, the server can drain the cell. If the server dies,
the kernel's robust mutex cleanup retires the mapping. The client must
rebind to a fresh server and file. No old values are restored. A paused
server is still the owner. This shares the Linux/glibc restrictions and
trusted, nonpersistent workload of the read experiment. No general
failover or durable writes are promised.

## Results

[Raw readings](lifetime-set.csv) compare the previous 500 ms registered
SET with two server-owned paths on the same patched server. Each row
below reports the median of 21 block means in ns per SET, with 65,536
individual operations under a single grant per block. The private scratch
control stores a 64-bit value without checking ownership or publishing to
a server. It is not a cache implementation.

| Linux host and client build | Clock | Fresh | Hint | Scratch |
| --- | ---: | ---: | ---: | ---: |
| ARM64 VM, generic | 25.30 | 5.67 | 4.74 | 0.36 |
| ARM64 VM, armv8.4-a | 21.06 | 4.69 | 4.73 | 0.36 |
| EPYC 9V74, dispatched | 31.75 | 4.48 | 3.80 | 0.35 |
| EPYC 9V74, inline | 31.67 | 6.24 | 3.81 | 0.31 |

Each block shuffles the three real paths on fresh servers, using the
same random trace of 256 registered handles and changing binary values.
The native loop checks each commit. After it, a separate connection
checks the last write via TCP and verifies every final value. Timings
exclude process startup, registration and construction of the trace.
There is no simultaneous TCP traffic in timed loops. Neither candidate
hit 2 ns. Both beat the clocked baseline in all 21 long blocks on each
build. The client architecture variants ran sequentially.

### Grant acquisition through the first verified TCP GET

Median total µs measured by the Python driver, including obtaining the
grant, hint preparation where applicable, the native loop and a TCP GET
that forces the drain. This interval ends before baseline session close
and verification of the remaining keys. It includes scheduling overhead.

| Host | SETs | Clock | Fresh | Hint |
| --- | ---: | ---: | ---: | ---: |
| ARM64 generic | 1 | 324.58 | 345.88 | 309.13 |
| ARM64 generic | 256 | 690.71 | 693.96 | 643.88 |
| ARM64 generic | 65,536 | 2,079.38 | 687.25 | 633.58 |
| EPYC dispatched | 1 | 112.42 | 88.49 | 89.92 |
| EPYC dispatched | 256 | 304.14 | 273.46 | 272.16 |
| EPYC dispatched | 65,536 | 2,446.93 | 631.38 | 592.64 |

The first competing TCP GET alone took 261 µs at the median after
65,536 hinted writes on EPYC dispatched, versus 290 µs with the clocked
baseline. Short grants can erase most of the loop gain. The generic ARM
hint variant won only 12 of 21 256-write blocks on the wider interval.

## Reproduction and verification

From a disposable checkout at or after 61ad61f use the
[Linux build procedure](lifetime.md), applying these patches in order
before building the server and client. Use assertions and Python 3.10+.

```sh
git apply bench/linux/local-arm64.patch
git apply bench/linux/lifetime.patch
git apply bench/linux/lifetime-set.patch
export BLOOD_CC=clang-19 BIN=./bcache PYTHONPATH=bench/local
blood check .
blood --frozen build --release bcache.main -o bcache
clang-19 -O3 -Wall -Werror -I. -pthread -shared -fPIC bench/linux/lifetime_set.c -o bench/local/client.dylib
python3 bench/local/check_handles.py
python3 bench/linux/check_lifetime.py
python3 bench/linux/lifetime_set.py
clang-19 -O3 -Wall -Werror -I. -pthread -shared -fPIC -DTEST_COMMIT_DEATH bench/linux/lifetime_set.c -o bench/local/client.dylib
python3 bench/linux/check_lifetime_set.py
```

The second ARM run adds `-march=armv8.4-a` only to the client on the
M2 Pro LinuxKit VM. For [native x86-64](https://github.com/armancharan/bcache/actions/runs/53051459828)
use the -mcx16 wrapper and client flags in lifetime.md. Both architectures
ran the lifecycle checks and 100 competing TCP GET races per variant,
checking the exact committed prefix. The additional instrumented tests
ran only on ARM. They recreate an identical value and flags across
grants, stop the server beyond 500 ms, pause the writer between commit
and acknowledgement, kill each party separately and check 100,000
writes per variant against an independent reader. No timing data used
the instrumented client.

See [selective TCP handoff](lifetime-drain.md) for the follow-up experiment.
