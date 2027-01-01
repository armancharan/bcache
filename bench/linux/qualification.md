# Linux verification of the TCP performance milestone

## Overview

The [follow-up run](compatibility.md) records the later fixes and remaining failures.

The selected server source matches 3615270. On ARM64 Linux the full
suite did not pass. The [failure ledger](qualification.csv) records
the initial 107 unsuccessful cases and their follow-up results. **72
failures remained on both server builds**, five tests could not link
and one timing-sensitive case needs attention. The benchmarks establish
performance on their stated workloads. Release qualification remains open.

## Problem

The focused correctness checks for [key lookup](locality.md) and
[expiry renewal](renew.md) exercise a small part of the server. The full
suite includes macOS measurements, process settings, persistence, cluster
behavior, decimal operations and real Redis comparisons.

## Solution

Blood 0.0.19 and Clang 19, M2 Pro ARM64 Linux VM, Redis 8.12.2 with
matching CLI. Original server source 4f31d86, selected source 3615270.
The extra TLS Redis comparison was not configured. No assertion was
removed. The same test workspace was used for both executables.
Switching the server cannot compare code compiled directly into tests.

| Run | Picked | Passed | Failed | Link refused |
|---|---:|---:|---:|---:|
| Full selected build | 1,349 | 1,242 | 102 | 5 |
| Original server on those failures | 102 | 1 | 101 | 0 |
| Selected with absolute path and lsof | 102 | 25 | 77 | 0 |
| Original with absolute path and lsof | 102 | 26 | 76 | 0 |
| Six timeout cases, 180 s allowance per case, each build | 6 | 4 | 2 | 0 |
| One timing case, isolated, each build | 4 attempts | 4 | 0 | 0 |

Rows after the first are reruns, not additional coverage. Twenty initial
errors explicitly reported that ./bcache could not be found after a
directory change. The two environment fixes were applied together.
Of the 77 remaining failures, 76 failed at the same first diagnostic on
both builds. Six of those timed out at 30 seconds, including tests that
deliberately wait a minute. The two still failing with more time cover
shutdown signal behavior and MONITOR on a Unix socket. The other 70
include decimal compatibility differences and platform-dependent cases.
The container had IPv6 disabled. No production impact is inferred from a
test name alone. The five link refusals reference macOS measurement
symbols including proc_pid_rusage, proc_pidinfo and mach_timebase_info.

The selected build twice failed the requirement to observe more than
five intermediate hash sizes during an AOF rewrite. It observed five.
The recovered hash length, field values and deadlines passed. The original
passed the grouped case. Four standalone attempts per build passed
with the verdict cache disabled. This difference remains unresolved.

## Notes

Use the [test prerequisites](../../CONTRIBUTING.md#tests). The initial
20-minute external cutoff interrupted an earlier attempt without a final
report. The full run above completed without that cutoff. For future
Linux qualification start with the corrected environment and use a
separate server build for each source revision.

```sh
export BCACHE="$PWD/bcache" REDIS_SERVER="$(command -v redis-server)"
command -v lsof
blood test --slowest 12
# Isolate a reported case with its exact test name.
BLOOD_NO_VERDICT_CACHE=1 blood test -k 'fields that lapse while their hash'
```

A fresh full run in a Linux environment with IPv6, the platform-specific
measurements ported, and the remaining failures resolved is required
before reporting a clean suite.
