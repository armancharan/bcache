# What does a smaller cache save on misses?

At a 48 MiB `maxmemory` setting with `allkeys-lru`, bcache missed
28,149 of 4,194,304 lookups. Redis 8.12.2 missed 179,630 on the same
traces. That meant **151,481 fewer refills** with this working set.
The gap depended on the budget. Both served every lookup at 64 MiB.

At 32 MiB bcache held more keys but also used **more resident memory**.
The servers estimate memory differently. An equal application limit
does not imply an equal physical budget. For the separate experiment
with hard limits and eviction disabled see [session capacity](../pinned/rc2/README.md).

## Results

Each cell lists bcache followed by Redis. The hit rate combines all four
phases of each run, including the first accesses after loading. RSS is
the range of final Linux smaps_rollup readings for the server process.
The pair count is the number of distinct trace seeds at each limit.

| Limit MiB | Pairs | Hit rate (%) | Final RSS (MiB) |
|---:|---:|---:|---:|
| 24 | 2 | 86.29 / 84.11 | 33.5–33.7 / 32.4–32.6 |
| 32 | 4 | 90.67 / 87.74 | 41.9–42.2 / 40.4–40.6 |
| 40 | 2 | 95.00 / 91.70 | 51.1–51.1 / 48.6–48.7 |
| 48 | 4 | 99.33 / 95.72 | 55.5–55.6 / 56.6–56.7 |
| 56 | 2 | 100 / 99.76 | 54.5–54.7 / 64.5–64.5 |
| 64 | 2 | 100 / 100 | 54.6–54.7 / 68.9–68.9 |
| 80 | 4 | 100 / 100 | 54.5–54.6 / 66.7–66.9 |

Each fresh server receives 262,144 distinct 25-byte keys with 128-byte
binary values in shuffled order. Each of four phases has 262,144 GETs.
A batch selects 102 keys from a hot eighth and 26 from the rest without
replacement. The client checks every hit and refills every miss in a
separate pipeline before the next batch. No TTL, persistence or external
backend is involved. The trace models demand for refills. It cannot
predict the latency or cost of a real backend.

DBSIZE and INFO are separate observations. During initial load Redis
could continue evicting between them. At the end of every lookup phase
the client required the current population plus cumulative evictions
to equal all successful inserts. The report checks this again.

## Reproduce

The [initial run](https://github.com/armancharan/bcache/actions/runs/53344912626)
covered 32, 48 and 80 MiB. With two new seeds the
[next job](https://github.com/armancharan/bcache/actions/runs/53347389867)
sampled three of seven limits per seed. A [third job](https://github.com/armancharan/bcache/actions/runs/53349704584)
completed the other four per seed. Server order reversed between seeds.
The first two jobs used hosted EPYC 7763 runners and the third an EPYC
9V45. All used the same [Linux executable](../pinned/rc2/README.md),
Redis 8.12.2 with jemalloc 5.3.0 and loopback TCP.

Audit the archived results from the repository root with Python 3.12.

```sh
python3 bench/linux/eviction/lru_report.py
```

For fresh trials use Linux, redis-py 6.4.0 in a virtual environment,
Redis 8.12.2 on PATH and a trusted bcache executable. The client uses
the [disposable server helper](../snapshot/snapshot.py). The report
reads only the archived jobs. Keep fresh outputs separate.

```sh
set -e
export BIN="$PWD/bcache" PYTHONPATH=bench/linux/snapshot
for job in initial sweep remaining; do
    python3 bench/linux/eviction/lru.py "$job" > "$job.log"
done
```
