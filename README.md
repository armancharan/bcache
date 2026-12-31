# bcache

A Redis-compatible server, written in [Blood](https://blood-lang.org). Programs in any language can use it through a Redis client, and Blood programs can also [embed it](GUIDE.md#inside-a-blood-program). It keeps strings, hashes, lists, sets, sorted sets, streams and vectors in memory, and answers the same 316 commands as Redis 8.12.2, [with some differences](LIMITS.md). It can save to disk, replicate and run as a cluster, also together with Redis.

**Early release, macOS only.** Not tested on Linux, across machines, for longer than 20 minutes at a time, or through a real power cut. Nobody outside the project has audited the TLS code.

[Speed](#speed) · [Memory](#memory) · [Run it](#run-it) · [Settings](#settings) · [Features](#features) · [Commands](#commands)

## Speed

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/speed-dark.svg">
  <img alt="Bar charts of requests per second and of the slowest 1% for seven commands. The table below has the same figures." src="charts/speed-light.svg">
</picture>

bcache / Redis 8.12.2, **bold** when at least 5% better before rounding.

| | Batches of 16, thousand/s | One at a time, thousand/s | Slowest 1%, one at a time, ms |
|---|---|---|---|
| `SET` | **1,548** / 1,183 | **119** / 112 | **0.49** / 0.56 |
| `GET` | **1,575** / 1,435 | **119** / 113 | **0.59** / 0.66 |
| `INCR` | **1,637** / 1,406 | 118 / 117 | **0.52** / 0.57 |
| `LPUSH` | **1,536** / 1,239 | **122** / 114 | **0.44** / 0.76 |
| `SADD` | **1,650** / 1,404 | 115 / 110 | **0.66** / 0.78 |
| `HSET` | **1,686** / 1,253 | **120** / 113 | **0.44** / 0.77 |
| `ZADD` | **1,658** / 1,167 | **122** / 116 | **0.49** / 0.52 |

[Measured on 31 December 2026](LIMITS.md#speed-in-detail) with `redis-benchmark`, 50 connections, one key, 3-byte values and persistence off on an Apple M2 Pro. Each figure is the median of five runs. The machine was also doing other work.

## Memory

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/memory-dark.svg">
  <img alt="Bar chart of the memory of bcache as a share of that of Redis, across nine workloads. The table below has the figures." src="charts/memory-light.svg">
</picture>

| Memory | bcache | Redis 8.12.2 |
|---|---|---|
| Empty | **1.6 MiB** | 3.1 MiB |
| 32,768 keys, 100-byte values | **6.8 MiB** | 9.4 MiB |
| 32,768 keys, 10,000-byte values | 347 MiB | 349 MiB |
| 10,000 hashes of 10 fields, 6-byte values | **4.9 MiB** | 5.8 MiB |
| 32,768 keys, 1,000-byte values | **35 MiB** | 38 MiB |
| 1,000,000 keys, 3-byte values | **65 MiB** | 71 MiB |
| 10,000 hashes of 10 fields, 100-byte values | **14 MiB** | 18 MiB |
| A sorted set of 300,000 members | **14 MiB** | 21 MiB |
| A list of 1,000,000 numbers | **6.7 MiB** | 8.3 MiB |

One fresh process per case, measured with macOS `footprint` after loading. String and hash keys are 16 bytes. Bold means at least 5% less before rounding.

## Run it

You need an Apple silicon Mac, the Xcode command line tools, Blood 0.0.19 in `~/.blood/bin` and Homebrew’s `llvm@21`. From the source directory:

```sh
export PATH="$HOME/.blood/bin:$PATH"
export BLOOD_CC="$(brew --prefix llvm@21)/bin/clang"
blood load .
blood check .
blood --frozen build --release bcache.main -o bcache
./bcache
```

Then `redis-cli -p 16380 SET greeting hello EX 60` in a second terminal.

| Started | Listens on | Memory limit | Saves |
|---|---|---|---|
| With no arguments, `BC_*` settings only | `127.0.0.1:16380` | 2 GiB | Nothing |
| With a configuration file or command-line settings, as Redis | Every address, port 6379, protected mode | None | Snapshots on a schedule |

Plain connections carry passwords and data in clear text.

## Settings

Redis configuration files, command-line settings and `CONFIG SET` work too. The [guide](GUIDE.md) explains each of these.

| | |
|---|---|
| Listen | `BC_PORT=7000` `BC_BIND="127.0.0.1 ::1"` `BC_CLIENTS=20000` |
| Memory | `BC_MEMORY=512mb` `BC_EVICTION=allkeys-lru` |
| Access | `BC_PASSWORD` `BC_USERS=users.acl` |
| TLS | `BC_TLS_PORT=6380` `BC_TLS_CERT_FILE` `BC_TLS_KEY_FILE` `BC_TLS_CA_CERT_FILE` `BC_TLS_AUTH_CLIENTS` |
| Save | `BC_SNAPSHOT=dump.rdb` `BC_SNAPSHOT_TIMES`, and either `BC_APPENDONLY=yes` or `BC_SAVE=data.log` with `BC_SYNC` |
| More servers | `BC_REPLICAOF="127.0.0.1 6379"` `BC_CLUSTER=nodes.conf` |
| Watch | `BC_NOTIFY=KEA` `BC_DEBUG_COMMAND=local` |

## Features

| | bcache | Compared with Redis 8.12.2 |
|---|---|---|
| **Data** | Strings, hashes, lists, sets, sorted sets, streams, arrays, vector sets, bitmaps, HyperLogLog, places | [Some options, replies and encodings differ](LIMITS.md) |
| Expiry | Keys, and fields and members of hashes and sets | The same |
| Eviction | `noeviction` `allkeys-lru` `allkeys-lfu` `allkeys-lrm` `allkeys-random` `volatile-lru` `volatile-lfu` `volatile-lrm` `volatile-random` `volatile-ttl` | The same |
| Largest value | 512 MiB | Can be set higher |
| `ARGREP` | No approximate patterns such as `cat{~1}` | Accepts them |
| **Running code** | Lua scripts and functions, with the debugger | [Differences](LIMITS.md#scripts-and-functions) |
| Transactions, blocking commands | With `WATCH` | [Differences](LIMITS.md#transactions-and-blocking-reads) |
| Modules | Cannot be loaded | `MODULE LOAD` |
| **Messages** | Pub/sub, key change notifications | [Differences](LIMITS.md#key-change-notifications) |
| Copies kept by clients | `CLIENT TRACKING`, by key or prefix | [Differences](LIMITS.md#clients-that-keep-copies) |
| **Saving** | Snapshots, append-only files, or a log of its own with checksums. `BACKUP` with append-only files | Each reads the other’s files, [for supported data](LIMITS.md#saving-to-disk) |
| Replication | From and to bcache and Redis | [Differences](LIMITS.md#replication) |
| Clusters | Of bcache, Redis or both | [Differences](LIMITS.md#clustering) |
| **Connections** | RESP2 and RESP3 over IPv4, IPv6 and Unix sockets, 10,000 clients by default | The same |
| Users | Several passwords each, with rules for commands, keys and channels | [Differences](LIMITS.md#users) |
| TLS | 1.2 and 1.3, for clients, replication and clusters | [Differences](LIMITS.md#encryption) |
| Watching | `INFO` `SLOWLOG` `LATENCY` `MONITOR` `HOTKEYS` | `INFO` gives `redis_version:8.12.2`, the version bcache is compatible with, beside its own |
| Client libraries | Checked with redis-py 8.2.1, ioredis 6.2.0 and node-redis 6.4.0 | The same replies. BullMQ 6.9.3 runs its jobs too |
| Databases | 16 by default, up to 10,000 | 16 by default |
| Systems | macOS | Linux, macOS and others |

[LIMITS.md](LIMITS.md) lists every difference we know of, and the [weak spots](LIMITS.md#known-weak-spots).

## Commands

The same 316 top-level names as Redis 8.12.2. [COMMANDS.md](COMMANDS.md) adds options and subcommands.

| | |
|---|---|
| Strings | `GET` `SET` `SETNX` `SETEX` `PSETEX` `GETSET` `GETDEL` `GETEX` `MGET` `MSET` `MSETNX` `APPEND` `STRLEN` `GETRANGE` `SETRANGE` `SETBIT` `GETBIT` `BITCOUNT` `BITPOS` `BITOP` `BITFIELD` `BITFIELD_RO` `BITRANGEINTARRAY` `LCS` `SUBSTR` `MSETEX` `DELEX` `DIGEST` |
| Counters | `INCR` `DECR` `INCRBY` `DECRBY` `INCRBYFLOAT` `INCREX` |
| Keys | `DEL` `UNLINK` `EXISTS` `TOUCH` `TYPE` `COPY` `RENAME` `RENAMENX` `EXPIRE` `PEXPIRE` `EXPIREAT` `PEXPIREAT` `TTL` `PTTL` `EXPIRETIME` `PEXPIRETIME` `PERSIST` `DUMP` `RESTORE-ASKING` `RESTORE` `BLESS` `SCAN` `KEYS` `RANDOMKEY` `DBSIZE` `FLUSHDB` `FLUSHALL` |
| Hashes | `HSET` `HSETNX` `HMSET` `HGET` `HMGET` `HGETALL` `HKEYS` `HVALS` `HLEN` `HSTRLEN` `HEXISTS` `HDEL` `HINCRBY` `HINCRBYFLOAT` `HRANDFIELD` `HSCAN` `HGETEX` `HSETEX` `HGETDEL` `HEXPIRE` `HPEXPIRE` `HEXPIREAT` `HPEXPIREAT` `HTTL` `HPTTL` `HEXPIRETIME` `HPEXPIRETIME` `HPERSIST` `HIMPORT` |
| Lists | `LPUSH` `RPUSH` `LPUSHX` `RPUSHX` `LPOP` `RPOP` `LLEN` `LRANGE` `LINDEX` `LSET` `LINSERT` `LREM` `LTRIM` `LPOS` `LMOVE` `RPOPLPUSH` `LMPOP` `BLPOP` `BRPOP` `BLMOVE` `BRPOPLPUSH` `BLMPOP` `LMOVEM` `BLMOVEM` |
| Sets | `SADD` `SREM` `SMEMBERS` `SISMEMBER` `SMISMEMBER` `SCARD` `SPOP` `SRANDMEMBER` `SMOVE` `SINTER` `SUNION` `SDIFF` `SINTERSTORE` `SUNIONSTORE` `SDIFFSTORE` `SINTERCARD` `SUNIONCARD` `SDIFFCARD` `SSCAN` `SADDEX` `SEXPIRE` `SPEXPIRE` `SEXPIREAT` `SPEXPIREAT` `STTL` `SPTTL` `SEXPIRETIME` `SPEXPIRETIME` `SPERSIST` |
| Sorted sets | `ZADD` `ZREM` `ZSCORE` `ZMSCORE` `ZINCRBY` `ZCARD` `ZCOUNT` `ZRANK` `ZREVRANK` `ZRANGE` `ZREVRANGE` `ZRANGEBYSCORE` `ZREVRANGEBYSCORE` `ZRANGEBYLEX` `ZREVRANGEBYLEX` `ZRANGESTORE` `ZLEXCOUNT` `ZRANDMEMBER` `ZPOPMIN` `ZPOPMAX` `ZREMRANGEBYRANK` `ZREMRANGEBYSCORE` `ZREMRANGEBYLEX` `ZUNION` `ZINTER` `ZDIFF` `ZUNIONSTORE` `ZINTERSTORE` `ZDIFFSTORE` `ZINTERCARD` `ZSCAN` `ZMPOP` `BZPOPMIN` `BZPOPMAX` `BZMPOP` `ZMOVE` `ZMOVEMEMBER` `BZMOVE` |
| Sorting | `SORT` `SORT_RO` |
| Places | `GEOADD` `GEOPOS` `GEODIST` `GEOHASH` `GEOSEARCH` `GEOSEARCHSTORE` `GEORADIUS` `GEORADIUS_RO` `GEORADIUSBYMEMBER` `GEORADIUSBYMEMBER_RO` |
| HyperLogLog | `PFADD` `PFCOUNT` `PFMERGE` `PFDEBUG` `PFSELFTEST` |
| Arrays | `ARSET` `ARMSET` `ARGET` `ARMGET` `ARGETRANGE` `ARINSERT` `ARRING` `ARSEEK` `ARNEXT` `ARLASTITEMS` `ARDEL` `ARDELRANGE` `ARLEN` `ARCOUNT` `ARSCAN` `ARGREP` `AROP` `ARINFO` |
| Vector sets | `VADD` `VSIM` `VREM` `VCARD` `VDIM` `VEMB` `VLINKS` `VINFO` `VSETATTR` `VGETATTR` `VISMEMBER` `VRANDMEMBER` `VRANGE` |
| Streams | `XADD` `XTRIM` `XDEL` `XDELEX` `XLEN` `XRANGE` `XREVRANGE` `XREAD` `XSETID` `XINFO` `XGROUP` `XREADGROUP` `XACK` `XNACK` `XACKDEL` `XPENDING` `XCLAIM` `XAUTOCLAIM` `XCFGSET` `XIDMPRECORD` |
| Saving | `SAVE` `BGSAVE` `BGREWRITEAOF` `LASTSAVE` `BACKUP` |
| Replication | `REPLICAOF` `SLAVEOF` `ROLE` `WAIT` `WAITAOF` `FAILOVER` `PSYNC` `SYNC` `REPLCONF` |
| Clustering | `CLUSTER` `TRIMSLOTS` `MIGRATE` `ASKING` `READONLY` `READWRITE` |
| Pub/sub | `SUBSCRIBE` `UNSUBSCRIBE` `PSUBSCRIBE` `PUNSUBSCRIBE` `PUBLISH` `PUBSUB` `SSUBSCRIBE` `SUNSUBSCRIBE` `SPUBLISH` |
| Transactions | `MULTI` `EXEC` `DISCARD` `WATCH` `UNWATCH` |
| Scripts and functions | `EVAL` `EVALSHA` `EVAL_RO` `EVALSHA_RO` `SCRIPT` `FCALL` `FCALL_RO` `FUNCTION` |
| Databases, also | `SELECT` `MOVE` `SWAPDB` |
| Connection | `AUTH` `PING` `ECHO` `QUIT` `RESET` `HELLO` `CLIENT` |
| Users | `ACL` |
| Watching | `SLOWLOG` `LATENCY` `MONITOR` `HOTKEYS` |
| Server | `INFO` `TIME` `LOLWUT` `MODULE` `SHUTDOWN` `DEBUG` `CONFIG` `MEMORY` `OBJECT` `COMMAND` |

## Read more

[Guide](GUIDE.md) · [Commands](COMMANDS.md) · [Limits](LIMITS.md) · [Architecture](ARCHITECTURE.md) · [Contributing](CONTRIBUTING.md) · [Open work](WORK.md) · [Report a security problem](SECURITY.md)

[Apache License 2.0](LICENSE), copyright 2026 Arman Charan. Parts of `lua` and `tls` come from others, under [their own licences](THIRD-PARTY-NOTICES.md). Not affiliated with Redis.
