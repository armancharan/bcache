# How much of the session gain survives a network delay?

With eight connections and about half a millisecond of extra round-trip
delay, bcache completed only 1.4% more operations per second at depth one
on the EPYC. Its memory advantage held. The median final server RSS was
206 MiB versus 279 MiB for Redis with or without the delay.

The [confirmation run](https://github.com/armancharan/bcache/actions/runs/53309070291)
used one hosted Linux x86-64 EPYC 9V45 runner. Each row is seven paired
trials. Throughput is the median of the within-pair bcache/Redis ratios.
Latency columns are medians of per-run p99 in µs for a whole batch.
Depth counts application operations sent together on each connection.

| Added round trip | Depth | Throughput | bcache p99 | Redis p99 |
|---|---:|---:|---:|---:|
| None | 1 | 1.139× | 110 | 99 |
| None | 16 | 1.677× | 233 | 508 |
| ≈500 µs | 1 | 1.014× | 583 | 614 |
| ≈500 µs | 16 | 1.077× | 610 | 758 |

At depth one, bcache had worse p99 without the added delay. With it,
eight connections waiting for one round trip at a time can do at most
about 16,000 operations/s before server and client costs. Both servers
reached over 14,000. This is a closed-loop measurement with fixed
concurrency. More connections, queueing, packet loss and real network
hardware can change the result. Measure on your application path before
forecasting a gain.

## What ran

The [same executable](https://github.com/armancharan/bcache/actions/runs/53306412255)
from a54aa96fa2961efe47c3e11e443e86cc7eb5d88d ran against Redis 8.12.2
with jemalloc 5.3.0. Both used TCP on loopback, no persistence, no
memory cap and the [session turnover client](../sessions.md). Each
process started with 1,048,576 sessions and handled 262,144 timed
operations. Client checks included final values and expiration times.
The server ran on one logical CPU separate from the two client CPUs.

Linux netem delayed packets on the loopback interface inside an isolated
network namespace. The requested 250 µs per direction appears as
249.984 µs in the [JSON record](confirmation/delay-250). Queue drops were zero.
This simulates propagation delay on one host. It does not measure
cross-host traffic.

The [first job](https://github.com/armancharan/bcache/actions/runs/53307040259)
on a Xeon 6975P-C **failed** after timing all trials. Its final check
expected the text 250us and tc printed 249us, so the post-run binary
checksum did not run. The [exploratory data](exploratory/) show depth-one
ratios of 1.308× and 1.047× before and after delay, respectively.
The confirmation used fresh seeds and ran the delayed condition first.
It recorded JSON alongside the text and checked the binary before and
after. Host and order both changed, so keep the two jobs separate.

## Recheck

Run the archived analysis with Python 3 from the repository root.

```sh
python3 bench/linux/delay/report.py
```

To run a fresh confirmation, use a disposable Linux host with sudo,
iproute2, util-linux, netem, Python 3, Redis 8.12.2 first on PATH and
a built bcache. Build the [flows client](../flows.md) as ./flows.
Start with no evidence directory. The script creates a private network
namespace for each condition, then drops privileges before starting the
client and servers. It leaves fresh logs in evidence/ and keeps the
archived inputs separate.

```sh
BIN=./bcache PYTHONPATH=bench/local sh bench/linux/delay/run.sh
```
