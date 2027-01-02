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
