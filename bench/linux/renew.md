# Expiring SETs over Linux TCP

## Overview

Build 3615270 improves 256-command batches of random 128-byte SETs
that refresh a one-hour expiry. [Native AMD EPYC 9V74 run](https://github.com/armancharan/bcache/actions/runs/53068670543)
and [raw results including the ARM VM](renew.csv). Five blocks per host.

| Host | Before M/s | After M/s | Redis M/s | Ratio | Batch p99 before → after | RSS before → after / Redis |
|---|---:|---:|---:|---:|---:|---:|
| x86-64 | 1.54 | 3.14 | 1.05 | 2.99× | 196 → 110 µs | 19.57 → 19.63 / 24.55 MiB |
| ARM64 | 1.93 | 3.33 | 1.20 | 2.77× | 173 → 114 µs | 17.93 → 18.05 / 21.19 MiB |

## Problem

A refreshing cache often writes SET with EX or PX. Previously these
five-argument frames left the plain SET path. Every command had to parse
all arguments and repeat lookup and storage checks.

## Solution

Use the normal parser and deadline conversion on the first command. For
a batch of existing live strings, verify the exact frame outside the
binary key and value, including the unit and deadline text. Reuse the
probed rows only for a matching prefix. Keep each write, expiry update,
reply, clock and accounting event in order. A changed option, missing key,
different shape or expired deadline resumes ordinary dispatch. The usual
safeguards exclude watched keys, persistence, LFU, observers and rehash.

## Notes

[Same 18-case method](cache.md). bcache used less memory than
Redis and had higher median throughput in all 18 cases on each host
for this candidate. Only 10 cases met the stricter cross-host check.
Three reached 2× on both. The earlier short-key build also won most
of these comparisons. Single-request changes are within plausible noise.
The gain here is specific to longer expiry refresh pipelines. Plain
128-byte SET at depth 256 on x86 went from 3.42 to 3.36 million/s.
No new persistent field was added. Total RSS rose slightly on the
target workload.

The [expiry check](check_renew.py) verifies changes of unit and duration
at group boundaries, fragmented requests, invalid time, WATCH, removal
of expiry and actual expiry. The ARM build passed 20 focused Blood tests.
The [separate decimal compatibility issue](../../LIMITS.md) remains.

For reproduction use 16f7550 as the prior server and 3615270 as the
candidate. Build both with the [locality toolchain](locality.md#notes).
Name them base and bcache respectively. After compiling the client, run

```sh
export PYTHONPATH=bench/local
python3 bench/linux/check_renew.py
sed 's/"base": ".\/base", "keys": ".\/keys"/"prior": ".\/base", "renew": ".\/bcache"/' bench/linux/cache_mix.py > renew_mix.py
BLOCKS=5 python3 renew_mix.py
```
