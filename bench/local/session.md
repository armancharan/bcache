# Session validation for individual registered GETs

## What changes

A registered eight-byte local GET takes an atomic snapshot after checking
the handle and session state. An absent inline value already requires
fallback. There is no need to read the clock to decide that. On a hit
the client rechecks activity and checks the monotonic deadline after
the snapshot, so a pause before the load cannot carry a successful time
check past expiry. The snapshot remains the observation point. Another
writer can still change the value while the GET is in flight.

The comparison uses nanoseconds directly. For representable deadlines
`floor(ns / 1000000) < until_ms` is equivalent to
`ns < until_ms * 1000000`. A deadline above the largest representable
nanosecond timestamp is always in the future. No clock sampling interval,
new thread, per-session state, mapping change or shared write was added.
The caller must keep the same trusted mapping and burst open for the
call. No change to SET, variable-size reads, grouped reads or TCP.

## Evidence

[Raw samples](session.csv) use 25 fresh servers per configuration. Each
block uses a shuffled order of native scalar loops with 65,536 reads of
the same random sequence of 256 warm handles with pending eight-byte
values, checking every result. Each call finishes before the next. The
timer covers the loop, excluding registration, session setup and drain.
Miss timing repeats a single invalidated handle after TCP DEL and excludes
fallback. Values below are medians of block means in ns per call.

| Host | Base | ns | Late | vDSO | Unsafe | Miss base | Miss late |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| M2 Pro macOS | 16.47 | 16.43 | 16.22 | – | 0.78 | 16.13 | 0.72 |
| ARM Linux VM | 19.77 | 18.06 | 18.31 | 17.53 | 2.36 | 18.83 | 4.39 |
| Xeon 6975P-C inline | 27.46 | 27.15 | 27.51 | 26.34 | 5.35 | 26.90 | 8.01 |
| Xeon 6975P-C dispatch | 25.16 | 25.17 | 25.59 | 24.63 | 1.51 | 25.11 | 1.41 |

Late won 19, 25, 10 and 2 of 25 paired hit blocks respectively.
Miss detection won all 25 on each. This trades 0.43 ns per warm hit on
the dispatched Xeon path for validation after the load and cheaper miss
detection. The miss test measures a hot absent cell. It cannot establish
the impact on an application paying for queue or TCP fallback. We kept
the portable check because it rejects snapshots taken after a pause
across expiry. The direct vDSO control still checks before the load.

- `base` checks time in milliseconds before the snapshot.
- `ns` loads the deadline first and compares nanoseconds before the snapshot.
- `late` uses the revised client. Miss columns compare base and late.
- `vdso` is a Linux-only control calling the monotonic clock via a resolved
  vDSO symbol before the snapshot. The normal client keeps the system API.
- `unsafe` skips validation and measures a checked atomic lookup with
  handle and presence checks. This is a diagnostic reference only.

The expiry test stops the server during an active session, verifies a
hit, waits 550 ms across the 500 ms deadline, and requires only the
unchecked control to return the old value. A cached successful check can
make the same mistake after an arbitrary scheduling gap. Other checks
cover stale handles, TCP replacement, deletion, TTL and clock arithmetic
at and around exact boundaries. This does not establish crash detection
before expiry or guarantee timing on other hosts.

## Reproduction

Use the [registered benchmark setup](floors.md) in a disposable checkout.
Replace floor.c and floor.py with session.c and session.py respectively,
linking with `-ldl` on Linux. Run Python with assertions enabled and
compile without NDEBUG. The Mac used Apple clang and the ARM LinuxKit VM
used Clang 19 on the same M2 Pro. The [native x86-64 run](https://github.com/armancharan/bcache/actions/runs/53048167619)
uses the same inline and dispatched load configurations as the grouped
experiment. Compare each variant against its own baseline.

See also [independent expiry enforcement](expiry.md) for the worker and kernel timer controls.
