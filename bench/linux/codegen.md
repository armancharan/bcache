# SET code generation on Linux

## Overview

Keep #58. The earlier 8-byte plain SET slowdown did not repeat. At
depth 256, #58 was 0.4% above #56 on EPYC 9V74 and 2.0% above it on
Xeon 6975P-C. No variant improved this workload consistently while
preserving expiry throughput. The 50-client control still trails #56.

Median million SETs/s over loopback TCP. The expiry case uses 128-byte
values with EX 3600. The plain case uses 8-byte values.

| Build | EPYC plain 256 | Xeon plain 256 | EPYC expiry 16 | Xeon expiry 16 |
|---|---:|---:|---:|---:|
| #56 | 4.928 | 4.275 | 0.471 | 0.396 |
| #57 | 4.924 | 4.314 | 0.473 | 0.394 |
| #58 | 4.947 | 4.360 | 0.553 | 0.435 |
| Cold logging | 4.961 | 4.249 | 0.545 | 0.438 |
| Cold histogram growth | 4.950 | 4.288 | 0.553 | 0.439 |
| Short duration check | 4.915 | 4.329 | 0.548 | 0.439 |
| Alignment | — | 4.292 | — | 0.439 |
| Redis 8.12.2 | 1.959 | 1.802 | 0.425 | 0.359 |

- The strongest apparent plain SET gain was on 128-byte values. Cold
  logging gained 6.4% on EPYC but only 0.4% on Xeon. Expiry depth 256
  lost 5.0% on EPYC. The same variant lost 7.7% on the ARM repeat's
  8-byte case.
- At 50 clients, plain 128-byte depth 256, #58 trailed #56 by 2.4%
  on EPYC and 5.9% on Xeon. The short duration check reached #56's
  EPYC median, but trailed it by 3.0% on Xeon.
- Across 18 cases, median RSS for the short duration check fell 2.2%
  on EPYC and 2.4% on Xeon versus #58. Its median throughput changed
  by less than 0.2% on each. This small memory gain comes with an extra
  dependency on logging thresholds in the overwrite loop.

## Problem

[Shorter expiry batches](expiry-spans.md) changed only the renewal
handler. Plain SET still lost 2.2% in the last 8-byte EPYC comparison.
Changing one function can move others. A second possibility is that
materializing argument vectors or growing histograms in the inlined
accounting code increases the instruction footprint of every overwrite.
Neither observation alone proves an instruction-cache bottleneck.

## Experiments

Each row adds to the preceding version except alignment, which starts
from #58. The source trials kept command timing, counts and logging.

| Label | Change | Revision |
|---|---|---|
| base | Before the expiry work, #56 | a97c4e6 |
| prior | Live deadline checks, #57 | b06ec33 |
| current | Short expiry groups, #58 | 0074520 |
| cold | Move logging arguments into cold helpers and test eligibility once | 4583cf9 |
| growth | Also outline latency histogram growth | 6cf23c5 |
| fast | Skip the eligibility check below 1 µs when the callers have excluded hot keys and zero thresholds | e516544 |
| aligned | Ask LLVM to align functions in the overwrite compilation unit to 128 bytes | 0074520 with the experimental wrapper |

### Generated code

The ARM64 Linux VM and native Linux runners did not expose usable
hardware counters. Function size, placement and scheduled CPU time are
observable. Instruction-cache miss rates and their contribution to latency
remain unknown. A smaller function includes fewer static instructions,
but that does not tell us how many execute on a request.

The symbol-enabled ARM build changed the executable code. The compiler
also bypassed the first link-map wrapper. Instead, capture the compiler's
object files, then search the stripped executable for a unique contiguous
match of each function's instruction mnemonics. This tolerates relocation
differences and ignores operands. An address of `-` means no unique match.
The capture builds of #57, #58 and cold on ARM matched their corresponding
ordinary release executables byte for byte in the same checkout.

### Measurement

[First native run](https://github.com/armancharan/bcache/actions/runs/53127789131)
and [second native run](https://github.com/armancharan/bcache/actions/runs/53128874036).
Each used nine shuffled blocks per workload. The ARM64 VM used five
per run. Keep comparisons within runs. Each ratio divides the medians.
Win counts in the text refer to throughput. The general cache report
counts a win only when throughput improves and RSS is lower together.

One TCP connection, distinct CPU cores for client and server, persistence
off, 65,536 random-key candidates, 8 or 128 bytes per value, EX 3600 for
expiry. Check every response, final contents from a second connection
and sampled TTLs. CPU is main-thread scheduled time divided by commands,
including socket processing. Tail latency is p99 per batch and RSS is
the process measurement after each case. The separate redis-benchmark
control uses 50 clients, 128-byte plain SET and depth 256. It checks server
command counts and misses and has coarser timing resolution.

[First x86 samples](codegen-discovery-native.csv) · [Second x86 samples](codegen-repeat-native.csv) ·
[First ARM samples](codegen-discovery-arm.csv) · [Second ARM samples](codegen-repeat-arm.csv) ·
[50-client samples](codegen-clients.csv)

## Notes

[Static code measurements](codegen-shapes.csv) show the same overwrite
mnemonics on #57 and #58. The function moved 576 bytes on Xeon and 512
bytes on ARM. On Xeon, moving argument reconstruction out of line cut
the function from 8,557 to 3,901 bytes. Outlining histogram growth too
reduced it to 3,455 bytes. Helpers live elsewhere in the executable.
Alignment moved the #58 function 1,408 bytes on Xeon with unchanged
mnemonics. Throughput fell 1.6% for 8-byte plain SETs while 50-client
throughput rose 3.0%. More alignment or fewer static instructions alone
do not explain the earlier regression.

The ARM builds of #58 and all three source variants passed 24 focused
Blood tests. The TCP runs exercise resets, toggling latency tracking,
binary slow-log arguments, expiry, fallback and peer readback. The
deterministic bucket test also caught a disposable build that doubled
percentile samples while still passing the separate LATENCY HISTOGRAM
check. The full suite was not rerun.

### Reproduction

Use the [Linux toolchain](locality.md#notes) with Blood 0.0.19 and
clang-19. The [trial snapshot](https://github.com/armancharan/bcache/commit/351cb8d17d4286578c629f8335676a47a66f4705)
contains the object capture wrapper, disassembly script, driver labels
and exact build commands. The driver names the fast build bcache. The
discovery job omitted aligned. Recompute the 18-case results from
the repository root with the ordinary report tool.

```sh
python3 bench/linux/cache_report.py bench/linux/codegen-discovery-native.csv cold current 9
python3 bench/linux/cache_report.py bench/linux/codegen-repeat-native.csv aligned current 9
python3 bench/linux/cache_report.py bench/linux/codegen-repeat-arm.csv cold current 5
```
