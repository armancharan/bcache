# Can I take my sessions back to Redis?

In this [Linux rehearsal](https://github.com/armancharan/bcache/actions/runs/53316036217),
Redis 8.12.2 loaded both snapshots written by bcache. All 1,048,576
values and their absolute millisecond deadlines matched after rollback.
All 131,072 retired session identifiers were absent on each return.

This covers **offline RDB transfer of expiring binary strings in database
zero**. It does not establish live migration, AOF, replication, ACL,
module or other data type compatibility. Writers were stopped for each
handoff. Reverting to the original snapshot would discard subsequent
writes. The rollback here uses a fresh snapshot from the new writer.

## Rehearse with generated data

Use a disposable Linux x86-64 host, a trusted bcache build, Redis 8.12.2
on PATH, Python 3.12 and enough temporary storage for several 166 MiB
snapshots. Run as an unprivileged user in a clean environment without
server configuration overrides. The script launches its own loopback
servers in temporary directories and removes their data on exit.
It takes no customer data or running database address.

From the repository root, in a fresh Python virtual environment, run

```sh
python3 -m pip install redis==6.4.0
export BIN="$PWD/bcache"
python3 bench/linux/snapshot/controls.py
python3 bench/linux/snapshot/snapshot.py
```

The [controls](https://github.com/armancharan/bcache/actions/runs/53318384817) deliberately introduce a one-millisecond deadline change,
a reversed value or a retired identifier while keeping the population
constant. Each fault must be caught after Redis reloads the snapshot.
Look for six `rejected` lines across the two writers. The full trial must
print `round trips complete` and exit successfully.

## What the trial checks

1. Redis writes a single source RDB with 25-byte keys and reproducible
   128-byte values. Expiries begin two hours in the future.
2. Each server starts twice from fresh copies of that same file, in
   Redis, bcache, bcache, Redis order. The client compares every GET and
   PEXPIRETIME reply to expectations regenerated from the initial deadline and key index.
3. The server replaces every eighth session under a new key with new
   contents and a deadline 60 seconds later. It runs SAVE and stops.
4. A fresh Redis process loads the result. The client checks the size,
   all live records and absence of all retired identifiers. It also
   verifies that the original RDB digest has stayed unchanged.

## Startup observations

The [raw results](results.txt) include the executable hashes and each
snapshot digest. For imports of the same Redis source file, the two
observations per server were

| Server | Spawn to PONG (ms) | RSS at PONG (MiB) |
|---|---:|---:|
| bcache | 462.92, 421.14 | 206.5, 206.4 |
| Redis | 681.39, 706.50 | 254.8, 254.8 |

These are warm file-cache observations on one hosted EPYC 9V45 runner.
The harness reads the copy for hashing before startup. Times include
connection attempts and 5 ms polling. Each `ready` line records elapsed
milliseconds, smaps_rollup RSS and VmHWM through readiness in KiB. They
do not measure cold storage or the peak memory needed during SAVE.
The later Redis startups load different snapshots and are excluded from
the comparison.

The bcache executable came from [a54aa96](https://github.com/armancharan/bcache/commit/a54aa96fa2961efe47c3e11e443e86cc7eb5d88d).
Redis used jemalloc 5.3.0. This is a scoped recovery check. Before
considering a migration, rehearse your actual data types, a write
freeze and a verified restore on isolated copies.

## Can a Django cart survive the handoff?

The [Django trial](https://github.com/armancharan/bcache/actions/runs/53323329629)
ran twice with Django 5.2.20 and redis-py 6.4.0. First Redis 8.12.2
handled all three stages. Then the [same bcache build](../pinned/rc2/README.md)
handled the middle stage. Both passed.

1. Two clients create separate carts on Redis. Redis saves and stops.
2. The middle server loads the snapshot. One client adds an item and
   rotates its session key. The other logs out. A third cart expires.
   The middle server saves the remaining cart and stops.
3. Redis reloads the new snapshot. The current cookie returns two items
   with the original absolute expiry from stage two. The old, logged-out
   and expired cookies each return empty carts. Final logout removes the
   last session.

Use the isolated environment above with Python 3.12. Run from the
repository root with Redis 8.12.2 on PATH.

```sh
python3 -m pip install Django==5.2.20 redis==6.4.0
BIN="$PWD/bcache" python3 bench/linux/snapshot/cart.py
```

Look for both lines and a successful exit.

```text
cart round trip OK redis-server
cart round trip OK bcache
```

Django's test client exercises the view and session middleware in
process. Its built-in RedisCache talks to a real server over loopback
TCP. No HTTP listener or browser is involved. This uses generated data,
one application process and an offline handoff. Cache-only sessions can
be lost if the cache is cleared or entries are evicted. This check
doesn't exercise concurrent writers or establish a production cutover
procedure.

## What changes with larger Django carts?

On [one hosted Linux EPYC 9V74 runner](https://github.com/armancharan/bcache/actions/runs/53325710330),
bcache used less server RSS in all 12 pairs. After traffic, the reduction
was about 21% for a one-line cart, 13% for eight lines and 8% for 96.
Median client latency changed by less than 2% in every row.
For eight-line carts, bcache had higher p99 for both reads and edits
in three of four pairs.

Each cell below shows bcache followed by Redis 8.12.2. The table uses
medians of four fresh processes per server. RSS comes from Linux
smaps_rollup after loading and again after traffic, before verification.
It excludes the Python process. Latency includes Django SessionStore
construction, Python and loopback TCP.

| Cart lines | Sample bytes | Loaded MiB | After MiB | Read p50 µs | Edit p50 µs |
|---|---:|---:|---:|---:|---:|
| 1 | 68 | 30.5 / 34.7 | 30.5 / 38.5 | 108 / 109 | 325 / 328 |
| 8 | 209 | 49.3 / 52.9 | 49.3 / 56.6 | 109 / 110 | 330 / 331 |
| 96 | 1,969 | 270.3 / 289.6 | 270.3 / 293.6 | 121 / 122 | 369 / 371 |

The [client](cart_load.py) seeds 131,072 generated sessions through
Django RedisCache with 64-byte keys. Sample bytes are STRLEN for the
first value, which can differ from the average. One client runs 32,768
random session accesses per trial. About one in five reads also
increments a visit count and saves the session. The client checks owners
and previous counts, then reads every cart back and checks all contents.
The order of servers reverses between seeds. Client and server use
separate physical cores. This serial workload does not measure concurrent
capacity, request routing or browser latency.

Recompute the [archived results](carts.txt), including p99 and paired
counts, with Python 3.12. For a fresh run use the same isolated Django
environment as above on Linux with two available cores.

```bash
python3 bench/linux/snapshot/cart_report.py
set -o pipefail
BIN="$PWD/bcache" python3 bench/linux/snapshot/cart_load.py | tee carts-local.txt
python3 bench/linux/snapshot/cart_report.py carts-local.txt
```

The archived job checked the [RC2 executable](../pinned/rc2/README.md)
before and after the trial. The report checks the sample layout and
paired observations. Record your own binary digest separately.
