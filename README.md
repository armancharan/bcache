# bcache

A Redis-compatible server, written in [Blood](https://blood-lang.org). Programs in any language can use it through a Redis client, and Blood programs can also [embed it](GUIDE.md#inside-a-blood-program). It keeps strings, hashes, lists, sets, sorted sets, streams and vectors in memory, and answers the same 316 commands as Redis 8.12.2, [with some differences](LIMITS.md). It can save to disk, replicate and run as a cluster, also together with Redis.

**Early release for macOS.** Linux has been benchmarked on x86-64 runners and in an ARM64 VM. Testing across machines, beyond 20 minutes of continuous load and through a real power cut remains open. Nobody outside the project has audited the TLS code. The [Linux test suite still has failures](bench/linux/compatibility.md).

[Speed](#speed) · [Memory](#memory) · [Run it](#run-it) · [Settings](#settings) · [Features](#features) · [Commands](#commands)

## Speed

### Linux TCP · random cache traffic

With 50 connections and 256 commands per pipeline, bcache handled
**8.74 million SETs/s** against Redis 8.12.2’s **2.55 million** while
using **21% less resident memory**. With one outstanding command per
connection, bcache was about 2–3% slower and still used less memory.

```text
Linux TCP         Throughput relative to Redis         RSS
Redis             ████████                     1.00×  100%

1 connection
GET      × 1      ████████▍                    1.05×   83%
SET      × 1      ████████▌                    1.06×   83%
Mixed    × 16     ████████▌                    1.06×   83%
SET      × 256    ████████████████████▋        2.58×   83%
SET EX   × 256    ██████████████████████████▍  3.30×   79%

50 connections
GET      × 1      ███████▊                     0.97×   79%
SET      × 1      ███████▊                     0.98×   79%
GET      × 16     ████████▌                    1.07×   79%
SET      × 16     ████████▊                    1.09×   79%
GET      × 256    ███████████████▍             1.93×   79%
SET      × 256    ███████████████████████████▌ 3.43×   79%
```

Each row compares five-run medians on the same AMD EPYC 9V45 runner
with 65,536 keys, 128-byte values, loopback TCP and persistence off.
The multiplier after a command gives pipeline depth. RSS is total server
resident memory after the case, relative to Redis. Lower is better for RSS.

The single connection used a reply-checking client with 12-byte keys.
Mixed batches contain 14 GETs and two SETs. EX refreshes a one-hour expiry.
The 50-connection test used `redis-benchmark` with 16-byte keys.
[Full Linux results, latency, ARM64 and limitations](bench/linux/milestone.md)
· [Earlier memory locality experiments](bench/linux/locality.md)

### Mixed traffic with 32 hiredis clients

With hot and cold keys, misses, changing value sizes and expiry,
bcache handled **127,300 commands/s** against Redis’s **122,400** on
a Xeon 8573C at depth one. At depth 16 it handled **1.13 million/s**
against **862,400**. Server RSS was about 17% lower. In the ARM64 VM,
depth-one p99 was worse at 573 µs against 398 µs.
[Workload, latency and memory on both hosts](bench/linux/application.md)

### Earlier single-key measurements

At 50 connections, the standard Linux build handled **215,000 GETs/s** against Redis 8.12.2’s **197,000**. For SET with a pipeline of 16, it handled **2.99 million/s** against **2.38 million/s**. Results vary with client count and workload.

The next two tables show medians of five runs per server with `redis-benchmark`, one key, 3-byte values and persistence off. Throughput is in thousands of requests per second. Lower p99 means faster responses at the 99th percentile. **Bold** marks a result at least 5% better than every other result in its cell.

### macOS · Apple M2 Pro

Each cell shows **bcache / Redis 8.12.2**.

```text
macOS   Pipeline 16      Throughput relative to Redis
Redis   ████████████████             1.00×
SET     ██████████████████████▊      1.42×
GET     ██████████████████▏          1.13×
INCR    ██████████████████▉          1.18×
LPUSH   █████████████████████▍       1.34×
SADD    ████████████████████▉        1.30×
HSET    ██████████████████████████▎  1.64×
ZADD    ███████████████████████████▌ 1.72×
```

| Command | Pipeline 16, k req/s | One at a time, k req/s | One at a time, p99 ms |
|---|---:|---:|---:|
| `SET` | **2,119** / 1,488 | 156 / 161 | **0.407** / 0.471 |
| `GET` | **2,110** / 1,869 | 159 / 157 | **0.399** / 0.463 |
| `INCR` | **2,155** / 1,825 | 166 / 165 | **0.415** / 0.455 |
| `LPUSH` | **1,996** / 1,490 | 163 / 160 | **0.423** / 0.455 |
| `SADD` | **2,217** / 1,704 | 160 / 163 | **0.415** / 0.463 |
| `HSET` | **2,347** / 1,431 | 161 / 165 | **0.415** / 0.463 |
| `ZADD` | **2,283** / 1,330 | 159 / 160 | **0.415** / 0.471 |

### Linux · ARM64 VM on the same Mac

Each cell shows **bcache / experimental io_uring / Redis 8.12.2**. The VM had 10 vCPUs. Compare servers within each platform. The VM and native runs differ in kernel, scheduling and build environment.

| Command | Pipeline 16, k req/s | One at a time, k req/s | One at a time, p99 ms |
|---|---:|---:|---:|
| `SET` | **2,985** / 1,342 / 2,381 | 204 / 208 / 195 | 0.223 / 0.215 / 0.231 |
| `GET` | 3,003 / 1,639 / 2,950 | 215 / 205 / 197 | **0.207** / 0.223 / 0.223 |
| `INCR` | **3,030** / 1,139 / 2,874 | 212 / 215 / 198 | 0.215 / 0.207 / 0.223 |
| `LPUSH` | **2,421** / 1,156 / 2,179 | 210 / 207 / 196 | 0.207 / 0.215 / 0.223 |
| `SADD` | **3,135** / 988 / 2,825 | 211 / 209 / 196 | 0.207 / 0.207 / 0.223 |
| `HSET` | **3,058** / 890 / 2,242 | 211 / 212 / 198 | 0.207 / 0.207 / 0.223 |
| `ZADD` | **2,985** / 881 / 2,364 | 212 / 211 / 195 | 0.207 / 0.207 / 0.223 |

The standard Linux build led all seven pipelined tests. The [io_uring experiment](bench/linux/README.md) batches work across sockets and caps each receive at 128 bytes. A pipeline can span several such reads.

With **256 independent clients** alternating GET and SET on distinct keys, one outstanding request each, io_uring reached **120,600 requests/s at 2.53 ms p99**. Standard bcache reached 110,000 at 2.92 ms and Redis 110,600 at 2.77 ms. At 64 clients Redis had lower p99 than io_uring (0.76 vs 0.94 ms). The experimental patch is separate from the normal build.

[Method and limits](LIMITS.md#speed-in-detail) · [Mac runs](bench/mac.csv) · [Linux runs](bench/linux.csv) · [Mixed traffic](bench/linux/redis.csv)

## Memory

```text
macOS             Memory relative to Redis, lower is better
Redis             ████████████████████████  100%
Empty             ████████████             50.0%
Strings 100 B     ████████████████▋        69.1%
Strings 10 KB     ███████████████████████▉ 99.7%
Hashes 6 B        █████████████████▉       74.6%
Strings 1 KB      ██████████████████████▎  92.5%
Strings 3 B       ██████████████████████   91.9%
Hashes 100 B      ██████████████████▋      77.8%
Sorted set        ███████████████████▉     82.8%
List              ████████████████████     83.5%
```

| Memory | bcache | Redis 8.12.2 |
|---|---|---|
| Empty | **1.5 MB** | 3.0 MB |
| 32,768 keys, 100-byte values | **6.7 MB** | 9.7 MB |
| 32,768 keys, 10,000-byte values | 364 MB | 365 MB |
| 10,000 hashes of 10 fields, 6-byte values | **4.4 MB** | 5.9 MB |
| 32,768 keys, 1,000-byte values | **37 MB** | 40 MB |
| 1,000,000 keys, 3-byte values | **68 MB** | 74 MB |
| 10,000 hashes of 10 fields, 100-byte values | **14 MB** | 18 MB |
| A sorted set of 300,000 members | **11.1 MB** | 13.4 MB |
| A list of 1,000,000 numbers | **7.1 MB** | 8.5 MB |

The footprint that macOS reports, with 16-byte keys. Bold is at least 5% less.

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
