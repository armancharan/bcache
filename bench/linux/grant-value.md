# Publishing updates to a second client

## Overview

The clearest win on this ARM64 LinuxKit VM was publishing 256 distinct
updates. The same TCP protocol took 41–50% less time on bcache than
Redis 8.12.2. Single-update results were much closer and inconsistent.

## Problem

A local write loop omits both ownership setup and work a competing
client may encounter. A useful comparison should charge for both and
allow TCP clients to pipeline known updates.

## Solution

Each trial overwrites distinct registered eight-byte values, waits for
acknowledgement, then reads the last updated key through a second TCP
connection. Both TCP modes pipeline the same RESP SET frames and verify
all replies. The direct producer requests and primes a new grant each
time, uses prebound handles, and commits individually. It declares one
or 16 keys and uses an unrestricted grant for 256. Inputs are prepared
before timing. The last GET is verified inside the timer. All 256 final
values are verified after each block of updates. The standard server
launch disables persistence. The direct mode can defer unrelated work
past the GET and bypasses normal command accounting.

## Notes

Median of 21 randomized block medians, 20 timed cycles after two warmups
per size. Each cell gives the first run and repeat in µs. These are
loopback tests in a shared M2 Pro VM. Only the first two columns of
timings compare identical protocols.

| Updates | Redis TCP | bcache TCP | bcache direct then TCP |
|---:|---:|---:|---:|
| 1 | 162 / 175 | 157 / 147 | 149 / 157 |
| 16 | 239 / 265 | 172 / 185 | 182 / 192 |
| 256 | 657 / 671 | 389 / 338 | 314 / 279 |

At 256 updates bcache TCP won 19/21 blocks twice. Direct won 20/21
and 21/21 against Redis but only 9/21 and 10/21 at one update.
The dense case does not use the sparse optimization. This test does
not compare MSET, durability, steady-state throughput or remote hosts.
See [independent TCP calls and MGET](tcp-trials.md) for native x86 data.

Reproduce with the [declared grant build](lifetime-scan.md), uninstrumented
client, Redis 8.12.2 on PATH and the same BIN and PYTHONPATH. Run
`python3 bench/linux/grant_value.py` twice. [Raw nanoseconds](grant-value.csv).
