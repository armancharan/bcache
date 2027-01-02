# Limits and weak spots

What bcache does at its edges, so that you can decide whether it suits you. The [README](README.md) has the short version.

## Limits

| | |
|---|---|
| Bulk argument | Both servers default to 512 MiB. Redis can raise `proto-max-bulk-len` above that. bcache cannot. |
| One command | 2,147,483,647 arguments, as in Redis. Input that has arrived counts towards the memory limit until its command is complete. When a password is set, a client that has not given it can send 10 arguments of 16,384 bytes each. |
| Keys | As many as the memory limit holds. |
| Decimal increments | `INCRBYFLOAT`, `HINCRBYFLOAT` and `INCREX BYFLOAT` use the platform’s native `long double`. The precision and exponent range can differ across machines. Use integer commands when exact integer arithmetic matters. |
| Dates of hash fields and set members | About 15 to 30 bytes each, and about 60 in hashes of five fields. In Redis, 35 to 50. |
| Memory | The default is 2 GiB without arguments and unlimited with a configuration file or command-line settings. Use `BC_MEMORY=512mb` for 512 MiB or `0` for no limit. The count is an estimate. In earlier measurements with a full 64 MB limit the process took 47 to 77 MB, depending on the data. A full cache refuses writes that need room with `-OOM`. With `BC_EVICTION` it drops keys instead, choosing from a few at random as Redis does: those not used for a while (`allkeys-lru`), those used least often (`allkeys-lfu`), those not changed for a while (`allkeys-lrm`), or any (`allkeys-random`). `volatile-lru`, `volatile-lfu`, `volatile-lrm` and `volatile-random` do the same among keys with a date only, and `volatile-ttl` takes those that lapse first. |
| Connections | 10,000 at once, or set `BC_CLIENTS` from 1 to 50,000. When all are in use, up to 128 more wait about 400 ms for a place, first come first served, and are then told `ERR max number of clients reached` and closed. Any beyond those are told at once, as all are in Redis. Started with arguments, a server that may open too few files takes as many clients as Redis would, and fewer than 128 can wait. |
| Open files | One for each connection, plus up to 144. bcache raises its own limit to that, and exits with a message when the system does not allow it. |
| One reply | 1 GB, which matters for `MGET` and for reading a large collection whole. Read those in parts, with `HSCAN`, `SSCAN`, `ZSCAN`, or a range. Pipelines can return more. `XREAD` and `XREADGROUP` stop at about 512 MB and leave the rest for the next read. |
| Subscribers | A client with more than 32 MB of messages waiting is closed, and so is one with more than 8 MB waiting for 60 seconds, as in Redis. The same holds for clients that run `MONITOR` or `CLIENT TRACKING`, which Redis lets fall behind without end. |
| One transaction | 1 GB of queued commands and watched keys. Once its replies pass 1 GB, its remaining reads answer with an error, and so do `XREADGROUP`, `XCLAIM`, and `XAUTOCLAIM`, which then change nothing. Writes, `CLIENT`, `HELLO`, and `SELECT` still run, and only their replies of up to 256 bytes are kept. A command that would remove or replace a value and answer with it (`GETDEL`, `GETSET`, `SET` with `GET`, and the pops) changes nothing when its reply is longer, and answers with an error. A transaction always runs whole, so it can pass the memory limit, as in Redis. |
| Databases | 16, numbered from 0, or set `BC_DATABASES` from 1 to 10,000. A cluster has only number 0, as in Redis. Memory, eviction and the connection limit are shared by all. |

## Not supported

`MODULE LIST` names `vectorset`, as in Redis, but no module can be loaded: `MODULE LOAD`, `LOADEX` and `UNLOAD` answer what Redis answers until its configuration allows them. In `CLIENT LIST`, `argv-mem`, `obl`, `omem-shared` and `io-thread` are always 0, since commands are read where they arrived, replies have one buffer and there are no such threads; `rbp` equals `rbs`. For connections other than the one that asks, `cmd` names a command without its subcommand, such as `config` where Redis shows `config|get`. After a command that does not exist it still names the one before, where Redis shows `NULL`.

## What the server says about itself

- `HELLO` reports the bcache server name and version. The command inventory below compares names. Replies, options and side effects can differ.
- Both servers report 316 top-level commands. `COMMAND LIST` includes 149 subcommands in bcache and 152 in Redis 8.12.2. The three missing names are `MODULE LOAD`, `MODULE LOADEX` and `MODULE UNLOAD`.
- The summaries in `COMMAND DOCS` are written for bcache. It leaves out the complexity and the history of each command, and the summaries of four arguments. The notes in the key specifications of `COMMAND INFO` are left out too.
- `MEMORY USAGE` counts exactly and ignores `SAMPLES`. `MEMORY DOCTOR` has its own rules and words.
- `MEMORY STATS` has every field of Redis. `overhead.hashtable.expires` is 0, since a key and its date share one row, and the allocator's own figures are those that Redis shows when it is built with the allocator of the system.
- `MEMORY PURGE` answers `OK`. On Linux with glibc it asks the allocator to release unused pages synchronously. It may pause other clients and offers no guarantee of lower RSS. Restrict it with `-memory|purge` where appropriate. On other builds it does nothing. `MEMORY MALLOC-STATS` says that there are no such figures.

## Starting

bcache starts as `redis-server` does, with a configuration file, `-` for the standard input, or settings on the command line: `bcache redis.conf --port 7000`. The command line counts before the file, the file before the `BC_*` variables, and those before the defaults of Redis. Names of files in `BC_*` count from the folder that it was started in. Without any argument it has its own defaults, and only the `BC_*` variables count.

- Without arguments, bcache defaults to `127.0.0.1:16380`, a 2 GiB memory limit and no persistence. To bind externally in this mode, set a password or load an ACL file that prevents unauthenticated default access. A configuration file or command-line settings switch the defaults to port 6379, all interfaces, no memory limit and scheduled snapshots. Protected mode restricts remote access when the default user has no password. Set `bind` explicitly.
- `loadmodule` is refused: a module is compiled for the inside of Redis. `--sentinel` and `--test-memory` are missing. Settings that have one value here stop the start when they ask for another value.
- Messages go to `logfile`, or to the standard error where Redis uses the standard output. They have their own words. After the file is moved away, a new one is opened within a second of the next work.
- `CONFIG REWRITE` keeps who may read the file, where Redis makes it readable for all. It writes the settings in force, so a password from `BC_PASSWORD` is then in the file. A setting with a `BC_*` variable is written even when it has the default of Redis, so that the variable does not decide it again.
- `BC_SAVE` names a log in the format of bcache. While it is set, the file or the command line can only end that log, with `appendonly no`. `BC_SNAPSHOT` stands for `dir` and `dbfilename`, and each counts until a line sets it.
- After `rename-command`, the old name is unknown at once. In Redis a client that has just used the new name can still use the old one. A server where `CLUSTER` has another name can still be given slots, which fails in Redis. Neither can give slots away then.
- With `requirepass` and an ACL file that does not name the user `default`, bcache asks for the password. Redis lets everybody in.
- Linux requires numeric zone IDs on IPv6 loopback, for example `::1%1`. Link-local addresses also accept interface names. bcache stores link-local scope IDs in 16 bits and refuses larger ones on Linux.
- `bind` with a dash and no address after it is refused, and more blanks than one between addresses mean nothing. In `CONFIG SET bind`, Redis takes either as every IPv4 address.
- `CONFIG SET bind` keeps the addresses that stay open and opens new ones first, so clients can connect all the time. Redis closes all, and opens again.
- With `cluster-enabled yes`, the start needs `tls-cluster yes` or `cluster-bus-port-protected-mode no`, as in Redis. Without TLS nothing proves who a server is, so only trusted machines should reach the port for servers.
- `databases` can be at most 10,000.

## Settings

`CONFIG GET` knows every setting of Redis 8.12.2, with the same values when the servers start with a configuration file or settings, except those that the environment variables decide. Changes last until the next start, unless `CONFIG REWRITE` writes them to the configuration file. See Starting.

- These work as in Redis: `acl-pubsub-default`, `acllog-max-len`, `aof-load-corrupt-tail-max-size`, `aof-load-truncated`, `aof-rewrite-incremental-fsync`, `aof-timestamp-enabled`, `aof-use-rdb-preamble`, `appendfsync`, `appendonly`, `auto-aof-rewrite-min-size`, `auto-aof-rewrite-percentage`, `backup-sealed-ttl`, `bind-source-addr`, `bitmap-default-roaring`, `busy-reply-threshold`, `client-output-buffer-limit`, `client-query-buffer-limit`, `cluster-allow-pubsubshard-when-down`, `cluster-allow-reads-when-down`, `cluster-allow-replica-migration`, `cluster-announce-bus-port`, `cluster-announce-hostname`, `cluster-announce-human-nodename`, `cluster-announce-ip`, `cluster-announce-port`, `cluster-announce-tls-port`, `cluster-bus-port-protected-mode`, `cluster-link-sendbuf-limit`, `cluster-migration-barrier`, `cluster-node-timeout`, `cluster-preferred-endpoint-type`, `cluster-replica-no-failover`, `cluster-replica-validity-factor`, `cluster-require-full-coverage`, `cluster-slot-migration-handoff-max-lag-bytes`, `cluster-slot-migration-write-pause-timeout`, `cluster-slot-stats-enabled`, `key-memory-histograms`, `latency-monitor-threshold`, `latency-tracking`, `latency-tracking-info-percentiles`, `lfu-decay-time`, `lfu-log-factor`, `locale-collate`, `loglevel`, `masterauth`, `masteruser`, `max-new-tls-connections-per-cycle`, `maxclients`, `maxmemory`, `maxmemory-clients`, `maxmemory-eviction-tenacity`, `maxmemory-policy`, `maxmemory-samples`, `min-replicas-max-lag`, `min-replicas-to-write`, `no-appendfsync-on-rewrite`, `notify-keyspace-events`, `off-cpu-tracking`, `propagation-error-behavior`, `repl-backlog-size`, `repl-backlog-ttl`, `repl-ping-replica-period`, `repl-timeout`, `replica-announce-ip`, `replica-announce-port`, `replica-announced`, `replica-ignore-maxmemory`, `replica-priority`, `replica-read-only`, `replica-serve-stale-data`, `requirepass`, `save`, `shutdown-on-sigint`, `shutdown-on-sigterm`, `shutdown-timeout`, `slowlog-entry-max-argc`, `slowlog-entry-max-string-len`, `slowlog-log-slower-than`, `slowlog-max-len`, `stop-writes-on-bgsave-error`, `stream-idmp-duration`, `stream-idmp-maxsize`, `stream-node-max-bytes`, `stream-node-max-entries`, `stream-stats`, `tcp-keepalive`, `timeout`, `tls-auth-clients`, `tls-auth-clients-user`, `tls-ca-cert-dir`, `tls-ca-cert-file`, `tls-cert-file`, `tls-client-cert-file`, `tls-client-key-file`, `tls-client-key-file-pass`, `tls-cluster`, `tls-expected-peer-name`, `tls-key-file`, `tls-key-file-pass`, `tls-port`, `tls-prefer-server-ciphers`, `tls-replication`, `tracking-table-max-keys`, `zset-max-listpack-entries`, `zset-max-listpack-value`.
- These are taken and kept, and change nothing, since bcache stores data in its own way and has no use for them: `active-defrag-cycle-max`, `active-defrag-cycle-min`, `active-defrag-ignore-bytes`, `active-defrag-max-scan-fields`, `active-defrag-threshold-lower`, `active-defrag-threshold-upper`, `active-expire-effort`, `activedefrag`, `activerehashing`, `array-slice-size`, `array-sparse-kmax`, `array-sparse-kmin`, `cluster-compatibility-sample-ratio`, `crash-log-enabled`, `crash-memcheck-enabled`, `dynamic-hz`, `hash-max-listpack-entries`, `hash-max-listpack-value`, `hash-max-template-entries`, `hash-min-template-entries`, `hash-rdb-load-max-template-entries`, `hash-rdb-load-min-template-entries`, `hash-rdb-load-template-disassembly-threshold`, `hide-user-data-from-log`, `hll-sparse-max-bytes`, `hz`, `ignore-warnings`, `jemalloc-bg-thread`, `lazyfree-lazy-eviction`, `lazyfree-lazy-expire`, `lazyfree-lazy-server-del`, `lazyfree-lazy-user-del`, `lazyfree-lazy-user-flush`, `list-compress-depth`, `list-max-listpack-size`, `lookahead`, `max-new-connections-per-cycle`, `proc-title-template`, `rdb-del-sync-files`, `rdb-save-incremental-fsync`, `rdbcompression`, `repl-disable-tcp-nodelay`, `repl-diskless-load`, `repl-diskless-sync`, `repl-diskless-sync-delay`, `repl-diskless-sync-max-replicas`, `replica-full-sync-buffer-limit`, `replica-ignore-disk-write-errors`, `replica-lazy-flush`, `sanitize-dump-payload`.
- These take less than in Redis, as told under Encryption: `tls-ciphers`, `tls-ciphersuites`, `tls-dh-params-file`, `tls-groups`, `tls-protocols`. `tls-session-cache-size` and `tls-session-caching` do more than in Redis.
- Redis has settings that `CONFIG GET` shows only to those who ask by the whole name. All of them are here, and these work as in Redis:
  - `aof-disable-auto-gc`: the append-only files that a rewrite replaced stay on the disk and in the manifest until it is `no`. After a start without `appendonly`, setting it to `no` deletes them only with the next rewrite.
  - `cluster-ping-interval`: how often the servers of a cluster ask each other for a sign of life.
  - `cluster-slot-migration-max-archived-tasks`: how many finished moves of slots are remembered.
  - `cluster-slot-migration-sync-buffer-drain-timeout`: how long a move of slots waits for the last changes to arrive.
  - `config-rewrite-source-aware`, only at the start: `CONFIG REWRITE` leaves out what the command line gave and what did not change. A changed value of an included file goes to the end of the file. A setting that an environment variable decides is always written.
  - `key-load-delay`: a pause after each key that is loaded from a snapshot or moved with its slot.
  - `lazyexpire-nested-arbitrary-keys`: with `no`, `SCAN` and `RANDOMKEY` in scripts and transactions leave the expired keys that they come across. When every key has expired, `RANDOMKEY` gives nothing there. Redis hangs.
  - `lua-enable-deprecated-api`, only at the start: scripts and functions have `newproxy`, `setfenv` and `getfenv`. A finalizer (`__gc`) cannot use `redis.call` and the other functions that need the server. It gets an error, which ends the script that runs at the time.
  - `rdb-key-save-delay`: a pause after each key that is saved in a snapshot.
- These are shown to the same people. They are taken and kept, and change nothing: `loading-process-events-interval-bytes`, `prefetch-batch-max-size`, `repl-rdb-channel`, `use-exit-on-panic` and `watchdog-period`. A bcache follower always uses one connection for the snapshot and what comes after it.
- These are fixed at the start, as in Redis: `always-show-logo`, `aof-rewrite-cpulist`, `appenddirname`, `appendfilename`, `backupdirname`, `bgsave-cpulist`, `bio-cpulist`, `cluster-config-file`, `cluster-port`, `daemonize`, `disable-thp`, `enable-debug-command`, `enable-module-command`, `enable-protected-configs`, `io-threads`, `io-threads-client-types`, `logfile`, `pidfile`, `preload-file`, `rdbchecksum`, `replicaof`, `server-cpulist`, `set-proc-title`, `socket-mark-id`, `supervised`, `syslog-enabled`, `syslog-facility`, `syslog-ident`, `tcp-backlog`, `unixsocket`, `unixsocketperm`, `aclfile`, `cluster-enabled`, `databases`. A configuration file and the command line can set them. These have no effect: `always-show-logo`, the lists of processors, `disable-thp`, `io-threads`, `io-threads-client-types`, `set-proc-title` with `proc-title-template`, `socket-mark-id`, `supervised` and those that begin with `syslog-`.
- With `BC_SAVE` set, `appendonly` says `yes` and `CONFIG SET` cannot change it. `aof-rewrite-cpulist` is kept and binds nothing to a processor. `port`, `bind`, `bind-source-addr`, `protected-mode`, `dir` and `dbfilename` are configurable. `maxclients` can go up to what `BC_CLIENTS` was at the start.
- What those that are taken and kept would change is fixed here: values from `RESTORE`, from files and from a leader are always checked in full (`sanitize-dump-payload` only decides which of them `dump_payload_sanitizations` counts), nothing that clients store is ever written to the server's output (`hide-user-data-from-log`), and a follower keeps what its leader sends when its own disk fails (`replica-ignore-disk-write-errors`).
- `loglevel` chooses among few messages: bcache says less than Redis, and nothing more at `debug` and `verbose`. Scripts log at every level.
- `key-memory-histograms`, and `mem` in `cluster-slot-stats-enabled`, can be turned on at any time. Redis takes them only at the start. The sizes that they show are those of bcache.
- `maxmemory-clients` refuses sizes that do not fit in 63 bits. Redis takes some of them as other numbers.
- `maxmemory-clients` goes by the sizes that clients have in bcache. Input buffers grow by doubling, and small clients count far less than in Redis, so at the same limit other clients can go or stay.
- Linux supports `oom-score-adj` and `oom-score-adj-values` through the process's own `/proc/self/oom_score_adj`. The default is off. Relative mode uses the score inherited when enabled. Disabling restores that score. The kernel may refuse the requested change. CONFIG then fails. Role and background child updates are best effort and log failures. Other systems retain their prior restrictions.
- For numeric CONFIG options such as `hash-max-listpack-value`, a missing digit string before a valid unit can mean zero if the local C library accepts it. Use explicit numbers for portable configuration. The separate `maxmemory` and environment parsers still require digits.
- `maxmemory` refuses sizes that do not fit in 63 bits. `watchdog-period` keeps small positive values that Redis raises to twice its clock interval (200 ms at the default 10 Hz). Both servers refuse `CONFIG SET save 60`. With a trailing space, Redis takes `CONFIG SET save "60 "` as `60 0` and bcache refuses it.
- With `replica-read-only no`, a key that `COPY` or `RENAME` made on a follower lapses there too. In Redis it stays until the leader removes it. With `propagation-error-behavior ignore`, a follower that takes writes goes on after a failed command of its leader, and a follower that takes none copies everything again.
- `cluster-node-timeout` takes from 100 to 3,600,000 milliseconds, `proto-max-bulk-len` from 1 MB to 512 MB, `client-query-buffer-limit` only 1 GB or more, `busy-reply-threshold` keeps at most 1,000,000,000,000, and `cluster-link-sendbuf-limit` takes at most 9,223,372,036,854,775,807 bytes, half of what Redis takes. `auto-aof-rewrite-min-size` and `repl-backlog-size` take at most 1 PB.
- `client-output-buffer-limit` for `normal` is looked at once a second, and so is `timeout`. Clients of `MONITOR` have the limit of `pubsub`. A follower that is being filled may get one value that is longer than its limit.
- A few refusals of numbers that are too large are worded differently.

## INFO

bcache counts commands, failures, errors, key lookups, expirations, evictions and connections. Compare the meaning of each field before comparing values across servers.

- With append-only logging enabled, `aof_cmd_duration` estimates the time in microseconds spent executing commands that added to the log since its last rewrite. A command that produces several records is timed once.
- Without a replication backlog, bcache counts logged commands for the offset in `INFO replication` and `ROLE`. A database selection inserted by the log writer does not count. Generated replication traffic can still differ. During an initial snapshot transfer to Redis, bcache showed `send_bulk` and offset 14 while Redis showed `send_bulk_and_stream` and offset 0.
- `redis_version` is 8.12.2, the version that bcache is compatible with, so that libraries which ask for a version start. `bcache_version` and `server_name` say what answers, and `loading` is also part of the server section.
- Fields about parts that bcache does not have show 0: defragmenting, threads for input and output, modules, hash templates, delayed sync counts (`aof_delayed_fsync`), and freeing in the background.
- Left out of the server section: `redis_git_sha1`, `redis_git_dirty` and `redis_build_id`, since this is no build of Redis, and `atomicvar_api`, since one thread does everything. `gcc_version` is `0.0.0`, as in a Redis that another compiler made. `hz` and `configured_hz` show the number that was set, although nothing here runs by the clock.
- `client_recent_max_input_buffer` and `client_recent_max_output_buffer` count what is held for a client between two rounds. What Redis reads into a buffer that all clients share is not part of either.
- `used_memory_startup` is 0, since the count begins with nothing. `used_memory_overhead` is what the rows of keys and the names beside them take, and what waiting commands, transactions, subscriptions and tracking hold. The buffers of clients, the backlog and the scripts have fields of their own and are not part of `used_memory`, so they are not part of this either. `used_memory_dataset` is the rest. `mem_allocator` is `libc`, and the fields that begin with `allocator_` and `rss_overhead_` say what Redis says when it is built with that one.
- `current_cow_size`, `rdb_last_cow_size` and their like are measured. On macOS Redis always shows 0 there. bcache adds up what the server and its copy each have for themselves, so memory that the server takes for new data meanwhile counts too. What a copy for a follower cost is not counted, and with `BC_SAVE` a rewrite makes no copy and `aof_last_cow_size` stays 0.
- `expired_time_cap_reached_count` counts the searches for lapsed keys that ended before all were seen. bcache ends them after a number of keys, and Redis after a time. `expired_stale_perc` and `expire_cycle_cpu_milliseconds` are those of the searches that there were, and bcache makes none while no date has passed.
- `reply_buffer_shrinks` and `reply_buffer_expands` count the buffers of bcache, which grow as soon as a reply needs it and shrink when it was sent.
- `io_threaded_total_prefetch_batches` and `io_threaded_total_prefetch_entries` stay 0, since bcache reads no keys ahead. `monotonic_clock` names the clock of macOS.
- `used_memory_scripts_eval` counts the names of cached scripts. Their code is part of `used_memory_vm_eval`.
- The modules section names no `vectorset`, since vector sets are not a module here. `HELLO` and `MODULE LIST` do name it.
- Percentiles in `latencystats` are at most 3 percent above the true time. Their steps are not those of Redis.
- The sizes of keys by kind (`keysizes`) are counted when asked for by name, or with `all` or `everything`. Plain `INFO` leaves them out, because it would look at every key. Redis includes them.
- `watching_clients` and `total_watched_keys` leave out clients whose `EXEC` is lost already. Redis goes on counting them after `FLUSHALL`, `FLUSHDB`, and `SWAPDB`. While clients watch more than 4,096 keys together, those whose `EXEC` is lost are counted too.
- When a script catches an error with `pcall` and then returns a new one with the same words, the two count as one.
- `avg_ttl` is the average over all keys with a date. Redis estimates it from samples.
- `subexpiry` in the keyspace section counts the hashes and sets that have a field or member with a date. Redis goes on counting some whose last date went with `SREM`, `SMOVE` or `HPERSIST`.
- After a restart from the log, `keyspace_hits` and `keyspace_misses` start from what reading the log counted, and the logs of the two servers hold different commands.
- `cluster_connections` counts the connections that are open, in and out. Redis counts two for each other server.

## Keys that stay when memory runs out

- When only a few keys are not protected by `BLESS`, bcache looks further for one to drop than Redis does. So Redis may pass its limit, by up to a quarter, where bcache still finds room.

## DEBUG

`BC_DEBUG_COMMAND` (`no`, `yes` or `local`) is `enable-debug-command`. The command and its wrong uses answer as in Redis, with these differences:

- `DEBUG DIGEST` and `DIGEST-VALUE` give the digest that Redis gives for the same data. A dataset can be compared across the two.
- `DEBUG OBJECT` names the row of the key where Redis has an address. `lru` and `serializedlength` are counted for bcache.
- `HTSTATS` and `HTSTATS-KEY` give the size of the table and the number of elements in bcache's own words. `STRUCTSIZE` says only `bits:64`. `LISTPACK` and `QUICKLIST` never find such a value, since there is none. `SDSLEN` shows no spare room. `MALLCTL` and `MALLCTL-STR` answer as Redis built without jemalloc.
- Accepted, and without effect here: `DICT-RESIZING`, `REPLYBUFFER`, `REPLY-COPY-AVOIDANCE`, `QUICKLIST-PACKED-THRESHOLD`, `ENABLE-KEYMETA-RUNTIME-REGISTRATION`, `SET-CRASH-WATCHDOG-TIMEOUT`, `KEYSIZES-HIST-ASSERT`, `STREAM-STATS-ASSERT`, `ALLOCSIZE-SLOTS-ASSERT`, `MARK-INTERNAL-CLIENT` and `REPL-PAUSE` with `before-rdb-channel` or `on-streaming-repl-buf`.
- `CLIENT-EVICTION` says that it is off. `INTERNAL_SECRET` finds none outside a cluster.
- `LOADAOF` with neither `BC_SAVE` nor append-only files answers with the error that Redis gives, but keeps the data, where Redis has emptied the databases by then. `RELOAD NOSAVE` without `BC_SNAPSHOT` is an error too. `RELOAD` without `BC_SNAPSHOT` goes through the file `bcache-reload-PID.tmp`, which is removed again.
- Inside `MULTI`, `DEBUG RELOAD` and `LOADAOF` run when the transaction has ended. They answer `OK`, whatever comes of them.
- What `RELOAD` brings back also goes to the log and to followers. In Redis it does not, and a later `LOADAOF` there brings back older data.
- `RELOAD NOFLUSH` without `MERGE` answers with an error at the first key that is there already. Redis ends.

## Scripts and functions

- In a forked Lua debugging session (`redis-cli --ldb`), `FLUSHALL` leaves the parent’s in-memory keys intact on both servers. With scheduled snapshots, bcache also preserves the parent’s saved snapshot. Redis 8.12.2 wrote an empty snapshot in this case.

- The memory that Lua takes is not part of `used_memory` and has no limit of its own, so a script that builds large tables can take all the memory of the machine. `INFO memory` shows it as `used_memory_vm_total`.
- Of what scripts ran with `EVAL`, the last 500 stay known to `EVALSHA`, as in Redis. `SCRIPT LOAD` keeps them until `SCRIPT FLUSH`.
- `redis.set_repl` selects which incremental writes go to the append-only log and to replicas. A later snapshot, full synchronization or log rewrite can include the current values of keys whose writes were suppressed.
- `redis.log` writes warnings to the standard error, and leaves the other levels out.
- `redis.REDIS_VERSION` is `8.12.2`, the version whose behaviour scripts get.
- While a slow script is set aside, the log is not rewritten, no snapshot starts, and no new follower gets its copy. All of it goes on once the script ends.
- `FUNCTION DUMP` lists libraries in the order in which they came. Redis can load it, and bcache loads those of Redis.

## Watching and ending a server

- `LATENCY` has no `eviction-lazyfree`, `command-unblocking` and `aof-write-pending-fsync`, since no second thread frees memory or writes to the disk, no `active-defrag-cycle` and no `module-acquire-GIL`. `aof-fsync` is an event of its own, since syncs happen between commands. `while-blocked-cron` is the time that loading stood still to serve clients. `LATENCY DOCTOR` and `LATENCY GRAPH` give the same facts as Redis in other words and another drawing.
- `HOTKEYS` counts the bytes of a command inside `MULTI` a few differently from Redis, and keys with equal counts can come in another order.
- `used_memory` counts data and what the server holds for clients, so an empty server says 0, where Redis says about 1 MB for itself. Large keys are freed at once by the command that removes them, so `lazyfreed_objects` stays 0.
- What the slow log keeps is not part of `used_memory`. For an `XREAD` that waited, it shows the ID that `$` or `+` stood for.
- `WAIT` and `WAITAOF` wait for all writes that the server has made so far, not only for those of the client that asks.
- A second Ctrl-C or `kill` ends the wait for followers, and the server still saves. Redis leaves at once, without saving, on a second Ctrl-C.

## Key change notifications

- While writes are paused, repeated `HMGET` calls can each report `hexpired` for the same field. The field stays hidden until deletion resumes.
- Keys that lapse while no command touches them are told of within about 10 milliseconds, measured with 300,000 keys. Redis finds them later, after seconds with many keys.
- A follower tells of the commands that its leader sends it, which are not always those that clients sent. As in Redis, `SPOP` arrives as `SREM`. Unlike there, `SORT` with `STORE` and `COPY` of a list arrive as `RPUSH`.
- `SORT` with `BY` or `GET` tells of missing keys in the order in which it looks at the members, which can be another than in Redis.
- `LCS`, `HTTL`, `XAUTOCLAIM`, `GEORADIUS`, `GEOSEARCHSTORE`, `ZUNION`, `ZINTER`, `ZDIFF`, `ZUNIONSTORE`, `ZINTERSTORE` and `ZDIFFSTORE` tell of no missing keys when their options are wrong. Redis looks for the keys before it reads some of the options.
- `SDIFFSTORE` and `PFMERGE` with keys that have lapsed can tell in another order than Redis, and `SDIFFSTORE` tells `expired`, not `del`, of a lapsed key that it would replace with nothing.
- Fields of one hash, or members of one set, that lapse at about the same time can be told of in several messages where Redis sends one.

## Transactions and blocking reads

- In a transaction containing `CLIENT REPLY OFF`, Redis sent the `EXEC` array header before suppressing replies. In the same sequence bcache sent no bytes during the observation period. Avoid changing reply mode inside a transaction.
- After `CLIENT REPLY OFF`, both servers leave a protocol error without a reply. bcache then closes the connection. Redis left it open.
- `MIGRATE` inside `MULTI` and `EXEC`, or in a script, can transfer a key in Redis. bcache refuses the operation and leaves the source key in place.
- In a cluster configured to allow reads while down, a write queued while the cluster was healthy committed on Redis after the outage. bcache returned `CLUSTERDOWN` at `EXEC` and kept the previous value.
- When several consumers block on `XREADGROUP`, the same entries can go to different consumers. In a three-consumer comparison, both servers delivered the first entry to the first consumer. Redis delivered the second entry to the third consumer and bcache to the second.

## Clients that keep copies

- When `VREM` or `VSETATTR` names a missing element in an existing vector set, Redis sends an invalidation. bcache sends none.

## Names of encodings

For strings, `OBJECT ENCODING` reflects how a value was built. For example, appending to an existing string reports `raw`, and incrementing 5 by 1 with `INCRBYFLOAT` reports `embstr`. bcache keeps that history in memory. Rebuilding a value from a snapshot can change the reported encoding.

A list in a single packed block reports `listpack`. Other lists report `quicklist`. bcache packs up to 8,184 bytes per block. Its entry sizes and rules for shrinking a list differ from Redis, so the name may change at a different point.

`OBJECT ENCODING` says `hashtable` for every hash and set, however small. Redis says `listpack`, `listpackex`, `intset` or `template-listpack` for some.

## Strings

- Use exact option names. With a trailing NUL byte on `NX` in `SET`, `PERSIST` in `GETEX` or `BIT` in `BITCOUNT`, Redis accepted the option and bcache returned a syntax error.
- `LCS` compares every byte of one value with every byte of the other, and makes other clients wait while it does. It refuses the same sizes as Redis: two values of 11,584 bytes still fit.
- `BITFIELD` does not write past 512 MB. Redis lets a field that starts in the last bytes end a few bytes later.
- Compressed bitmaps, which `bitmap-default-roaring yes` makes: a `BITOP` whose result would take more than 512 MB of memory is refused with the error that Redis gives when memory runs out. `MEMORY USAGE` differs, since the parts are held in another way. `RESTORE` refuses a damaged value that runs on into its own checksum, which Redis takes.
- `SET` with `GET` and a malformed digest after `IFDEQ` or `IFDNE` gets one reply, the error. Redis sends the old value and then the error, which leaves the client one reply ahead.

## Sorting, places and estimates

- `KEYS` and the `SCAN` family compare bracket ranges in the native C `char` order, like Redis. Binary ranges crossing 0x80 can select different names on ARM64 Linux and x86-64. Other matchers, including ACL patterns, retain signed byte order.
- For `SSCAN`, bcache uses `set-max-intset-entries`, `set-max-listpack-entries` and `set-max-listpack-value` to decide when to start paging a set. These settings do not change its physical storage. A set of 300 integers at default settings returns in one page and in the order of its numbers, as in Redis. For a set that is paged the order, cursors and page sizes can differ. Iterate until the cursor returns to zero.
- Use a single score for lexicographic ranges in a sorted set. With unequal scores, the two servers select the same members only while the set has kept to 128 members of up to 64 bytes. In larger sets Redis starts from a place that depends on chance.
- `SORT` with `ALPHA` compares bytes. Redis follows the language settings of its system.
- Members that `SORT` finds equal, because they have the same weight with `BY` and `ALPHA` or none at all, come in any order. So do places at the same distance.
- A large set that `SORT` is told not to sort comes in an order of its own, as in Redis, where that order is another.
- Distances that `STOREDIST` keeps can differ from those of Redis in the last digit, as they do between Redis on two systems. Distances in replies have four digits after the point and are the same.
- When `BITFIELD` or `SETRANGE` has written over bytes inside a HyperLogLog, `PFADD` may leave a value whose bytes differ from those in Redis.
- A single-key `PFCOUNT` can store a fresh estimate. After `PFADD`, this counted as a change, invalidated tracked copies and caused a watching transaction to abort on both servers. Repeating the count with the estimate already cached did none of those things.
- `PFDEBUG SIMD` always says `disabled`, since there is one way of counting here. For a word other than `ON` and `OFF`, Redis sends two replies and bcache one.
- `LOLWUT` draws a picture of its own.
- `PFCOUNT` of a damaged value that counts to infinity is 9223372036854775807. Redis gives -9223372036854775808.

## Arrays

- The first three fields of `ARINFO` are those of Redis: the number of items, the length, and the next index. The fields about layout describe the blocks of bcache, so their numbers differ.
- `MEMORY USAGE` counts what bcache uses.
- `ARGREP` with `RE` supports classes, groups, choices, counts, lazy repeats, `\b`, `\<`, `\>` and `NOCASE`. Both servers reject back references. bcache rejects approximate matching such as `cat{~1}` with an invalid regular expression error. Redis supports it.
- `RE` finds some matches that Redis 8.12.2 misses: when a group that can be empty repeats, as in `(a?b*)+`; with `NOCASE`, when `\x41` stands beside other choices, as in `(?:\x41|b{2})`; and when choices follow an opening `\<`.
- `RE` treats a zero byte like any other. In Redis, `$` also matches before one.
- A pattern has at most 20,000 steps after its counts are written out, and at most 200 groups inside each other.

## Vector sets

- `VSIM` looks at a part of the set, as in Redis, and can miss an element. The two servers link elements in their own ways, so in large sets they can miss different ones. `EF` widens the search, and `TRUTH` looks at every element.
- One thread runs all commands. A `VADD` with a large `EF` makes other clients wait, and `CAS` is accepted and changes nothing. A long `VSIM` goes on between the commands of others.
- Vectors with a number that is infinite or not a number, or with a length above 3.4e38, are refused. Redis takes them. The scores of vectors with a length above 1.8e19 differ, since Redis cannot hold the square of such a length.
- Scores can differ from those of Redis in the last digits. With `Q8`, a number exactly between two of the 255 steps can go to the other one, which moves the score a little further.
- `REDUCE` takes at most 134,217,728 as the product of the two dimensions.
- `COPY` works. Redis refuses it for vector sets.
- Repeating `VADD` with the same element and coordinates returned zero and aborted a watching transaction on both servers. With a missing element, `VREM` and `VSETATTR` returned zero on both servers. Redis aborted the watching transaction and bcache let it run.
- `VLINKS`, `MEMORY USAGE`, and the fields `max-level`, `vset-uid` and `hnsw-max-node-uid` of `VINFO` tell about the inside of each server, so they differ.
- An empty attribute, as in `SETATTR ''` for a new element, is gone after a restart, as in Redis.
- `RESTORE` and snapshots refuse a set in which a link goes one way or leads nowhere.
- Some damaged values get another verdict from `RESTORE` than in Redis. bcache refuses strings with bytes left over, which Redis takes, and puts sets of integers that are out of order or hold duplicates right, which Redis refuses. Damaged streams, hashes with dates, sorted sets, lists and arrays can differ either way.
- A key that holds a vector set has a name of at most 536,870,904 bytes.

## Users

- Users stay on the server where they were made. Followers, the other servers of a cluster, `BC_SAVE` and `BC_SNAPSHOT` do not get them, as in Redis. Give each server its own `BC_USERS`.
- `BC_USERS` stops the start when the file is missing or has a mistake. When it does not mention the default user, that user has the password in `BC_PASSWORD`, or none.
- Rules can name commands that only Redis has, so a file from Redis can be kept as it is. Commands of Redis modules are unknown.
- A command that needs keys, and where they cannot be found, is refused with `-NOPERM` to users with rules for keys. Redis answers with what is wrong with the command, as in `ZUNION 5 a`.
- Two commands are for servers only: `CLUSTER SYNCSLOTS`, with which slots move, and `TRIMSLOTS`, which removes the keys of slots that another server has. A user with any limit gets them only from the rules `+cluster|syncslots` and `+trimslots`, not from `+@all`, a group, or `+cluster`. In Redis those are enough.
- A user with limits cannot send `REPLICAOF` or `CLUSTER MEET` when that would tell `BC_PASSWORD` to the address they name. Set `BC_LINK_PASSWORD` to allow it.
- When a password is set for the first time, a client that connected before and has sent nothing yet must log in too. In Redis it need not.
- `ACL LOAD` and `ACL SAVE` are refused inside `MULTI`.
- `ACL LOG` cuts names to 1,024 bytes.
- `ACL GETUSER` and the file hold passwords as SHA-256, as in Redis, so short ones can be guessed by whoever reads them. `ACL GENPASS` makes long ones.
- Without TLS, passwords cross the network as they are.
- When several commands are sent at once, Redis 8.12.2 leaves out the reply to a wrong password while an earlier reply waits. bcache answers every command.

## Encryption

TLS is set up with Redis's settings, and at the start with variables such as `BC_TLS_PORT` for `tls-port`. The code for it is Blood's own, extended for bcache. Treat it as unaudited. Client certificates are required by default. With `tls-auth-clients optional`, a client may omit its certificate. Where it takes less than Redis with OpenSSL, it refuses:

- TLS 1.3 and 1.2 only. When `tls-protocols` names nothing newer than 1.1, the server does not start.
- In TLS 1.2 only ECDHE with AES-GCM or ChaCha20-Poly1305. `tls-ciphers` takes those six names, in capitals, and OpenSSL's words for them. A list that leaves none of them is an error, and so is `@SECLEVEL` above 2.
- `tls-groups` takes X25519 and P-256 only, and passes over the other groups that OpenSSL has. A list with neither is an error, and so are `DEFAULT` and `/`.
- DHE, CBC, the exchange of keys with RSA, and TLS 1.1 are left out because they are weak or obsolete. `tls-dh-params-file` is read and checked, and then not used.
- Clients can come back to a session, with a ticket or, in TLS 1.2, a session ID. bcache keeps the sessions and gives out only their names, so `tls-session-cache-size` counts all of them, with the certificates that the client showed. Sessions that take more than 8 KB are not kept, so clients that show very many certificates make a whole handshake each time. In Redis tickets do not count. With `tls-session-caching no` nobody comes back, where Redis goes on giving tickets for two hours. The time in `tls-session-cache-timeout` runs from the first handshake, and coming back does not renew it. A client's certificate is judged again each time. Early data is never taken, and bcache as a client always makes a whole handshake.
- Keys are RSA, P-256, P-384 or Ed25519. The server's own RSA keys have 2048 to 4096 bits. Whenever a TLS setting that is read anew changes, the primes of such a key are tested again, and nobody is served meanwhile. A key file with a password must be PKCS#8 locked with PBES2, PBKDF2 with SHA-2, and AES-CBC, as OpenSSL 3 and later write it. The older kind with `Proc-Type`, 3DES and scrypt are refused.
- The certificates in `tls-cert-file` must be in order: the server's certificate first, then each one that vouches for the one before. OpenSSL sends them as they are.
- Certificates of version 1, those of an authority shown as somebody's own, and those with an extension that is marked critical and is not known here are refused. So are certificates that Redis takes: with `extendedKeyUsage` marked critical, with `anyExtendedKeyUsage` even beside the right use, with a `keyUsage` that leaves out `digitalSignature`, with `keyCertSign` when they are no authority, or with a subject beside a `subjectAltName` marked critical. Intermediate authorities need `basicConstraints` marked critical, which Redis does not ask of them.
- `tls-expected-peer-name` looks at the names in `subjectAltName` only, not at the CN. Names that OpenSSL does not take, such as `*.example.com`, match nothing, where Redis then connects to nobody.
- Files in `tls-ca-cert-dir` are read at the start and when a file setting changes. Redis looks when it needs them.
- A handshake that takes longer than 10 seconds ends. Redis lets it stay until `timeout`.
- When clients send a broken record right behind good commands, the commands run, but the connection ends without their replies. Redis sends them first.
- An older server that does not say that it renegotiates safely is refused as a leader. Nobody can renegotiate.
- A client that is turned away before its handshake, because there are too many or because of `protected-mode`, sees the connection end without a reason, as in Redis.

## Saving to disk

`DUMP` writes Redis format 17. Older servers may reject it. Compression and collection layouts can differ. For a string of 1,024 repeated `a` bytes, Redis produced 33 bytes and bcache produced 1,037. Each restored the other’s payload in this comparison. Use `RESTORE` and check the result when testing interoperability.

The log, `BC_SAVE`:

- `BC_SAVE` names one file, in a format of its own. Redis cannot read it.
- With `BC_SYNC=everysec`, a crash of the whole system can lose about the last second. The sync runs between commands, so a slow disk delays every client.
- While a file is loaded at the start, clients are answered after every 2 MB of it. One larger value holds them up for as long as it takes.
- When the file cannot be written, writes are refused, reads go on, and a client whose write was not saved is disconnected without a reply. With `BC_SYNC=always` the server stops.
- When the end of the file was cut short, that part is dropped and the rest is loaded. Damage anywhere else stops the start.
- The log stores absolute expiry dates. A restart preserves those dates. If the host clock is wrong, keys may expire earlier or later than intended.
- When the server stops after a failed sync, the next start cannot tell whether everything in the file reached the disk.
- After a restart, consumers of a stream count as last seen at the start.

The append-only files of Redis, `BC_APPENDONLY=yes` or `CONFIG SET appendonly yes`:

- They are the files of Redis 8.12.2: a folder goes from one server to the other and back. A server has either these or `BC_SAVE`. `BC_SAVE` with `BC_APPENDONLY=yes` stops the start. With `appendonly yes` in a file or on the command line, `BC_SAVE` counts.
- They have no checksums, as in Redis. Damage that still reads as commands is not noticed. `BC_SAVE` notices it.
- Redis 8.12.2 leaves some changes out of its files, such as new numbers that `VADD` gives an element that is there, and a higher delivery count after `XREADGROUP` with an ID. bcache cannot read what is not there. It writes these down itself.
- `iids-duplicates` in `XINFO STREAM` counts from the last base file, since a message that comes twice is not written down.
- With `aof-use-rdb-preamble no`, pending entries of a stream whose messages are deleted are lost when Redis reads the files, as they are from its own. bcache keeps them.
- When a crash cuts a transaction short, bcache cuts the file off before its `MULTI`. Redis 8.12.2 can leave the `MULTI` in the file and then loses, at the start after that, what was written after it.
- A command for a database past `BC_DATABASES` stops the start. Redis goes on, and puts what follows in the wrong database.
- The manifest is read at the start only with `appendonly yes`, and otherwise when the files are first used. Redis always reads it, and does not start when it is wrong.
- Two servers cannot use the same folder at the same time. Redis does not check that. bcache deletes the unfinished `temp-` file of a first rewrite that was given up, and Redis leaves it.
- On Linux, a primary using `appendfsync everysec` can run one file sync in the background. `aof_pending_bio_fsync` reports whether a result is outstanding. The worker starts on demand and keeps a 128 KiB stack reservation and two event descriptors until exit. If setup fails, the server syncs on the event loop.
- A sync covers only the records submitted before it started. Appends can still block, and a slow drive can extend the window of unconfirmed writes beyond a second. Forced syncs, file changes and shutdown wait for outstanding work. Other platforms, replicas and `appendfsync always` still sync between commands. A failed append and a failed sync differ. An ordinary write can be acknowledged before a sync fails.
- A follower that gets everything anew goes on with the same files, which then say `FLUSHALL` and all keys. Redis begins new files.
- `BACKUP` builds a backup from Redis-style append-only files. bcache refuses it with `BC_SAVE`. In the tested setup with `backupdir` symlinked to a directory inside the data directory, Redis wrote the backup into the target. bcache refused `BACKUP START` and wrote no backup there.
- `BACKUP SEAL` inside `MULTI` seals what the whole transaction writes. Redis stops at that command.
- A standalone server can record a nonzero `startoffset` without ever having a follower. After three `SET` commands and a rewrite, both servers recorded 3 for the new incremental file.
- `aof_base_size` and `aof_current_size` begin at 66 in a new folder, where Redis says 0. `aof_rewrites_consecutive_failures` also counts rewrites that failed before the copy of the process was made.
- With `aof-use-rdb-preamble no`, the names that `IDMP` gave to messages since deleted are written down. Redis leaves those out when it reads the file, as it does with its own.
- A rewrite works on a copy of the process, as a background save does.
- The AOF directory and segment names are synced before publishing a replacement manifest. If the live manifest has been renamed but the final directory sync fails, bcache stops without deleting either generation. Check the storage error and preserve the entire directory before restarting.
- For local durability use `appendfsync always` with `no-appendfsync-on-rewrite no`, or check that `WAITAOF 1 0 <timeout-ms>` reports one local sync on the writing connection. With `everysec`, an ordinary write reply alone can precede that sync. A local sync does not ensure that a promoted replica has caught up.
- With `everysec` (including `BC_SYNC`), a blocked `WAITAOF` needing local confirmation can bring the next sync forward. Waiters share a sync. The minimum interval between sync starts adapts to the previous sync duration (four times its cost on the worker or ten times on the event loop, clamped to 10–1,000 ms). Frequent confirmations can increase disk traffic and delay other clients. Timeouts can still return zero local confirmations.

Snapshots, `BC_SNAPSHOT`:

- With scheduled snapshots and a complete dataset, normal shutdown via `SHUTDOWN`, SIGTERM or Ctrl-C saves a snapshot. `SHUTDOWN SAVE` requests one even with an empty schedule. `SHUTDOWN NOSAVE` skips the snapshot but still attempts to flush the log. A crash can lose changes since the last snapshot unless a log has recorded them.
- With scheduled snapshots, `FLUSHALL` saves an empty snapshot before the next write, even inside a pipeline, transaction or script. Later writes need another save or a log to survive a restart.
- With append-only files on, the snapshot is never loaded, as in Redis. With `BC_SAVE`, the log is loaded and the snapshot is not. Only a log that is new takes in the snapshot, before the server answers anyone.
- Every kind of value from Redis 8.12.2 and before can be loaded, and restored with `RESTORE`, except data of modules. A file that holds such data, functions from before Redis 7.0, or keys in a database past `BC_DATABASES` stops the start with a message that names it. Nothing is left out in silence.
- Files are not compressed, so they can be larger than those of Redis. Redis 8.12.2 loads them. Other versions were not tried.
- A log keeps the message names of `IDMP`, but not how many messages came twice: `iids-duplicates` in `XINFO STREAM` starts from 0 again. After a rewrite `iids-added` counts only the names still remembered. Snapshots keep both numbers.
- A background save works on a copy of the process. While it runs, the system needs more memory for whatever changes meanwhile, in the worst case as much again as the data.
- On a writable server, a failed timed or background save blocks writes with `-MISCONF` until a save succeeds, unless `CONFIG SET stop-writes-on-bgsave-error no` was sent or no times are set. A failed save is tried again after 5 seconds. On a read-only follower after a failed `BGSAVE`, bcache returned `READONLY` where Redis returned `MISCONF`. Both refused the write.

Both:

- A simulated sync failure followed by a failed rewrite kept the affected writes unconfirmed until a new base file was installed. The Linux [power-cut model](bench/linux/power_cut.py) discards unsynced changes, tests an early manifest rename and injects directory sync failures. These checks assume the filesystem and device honour flushes. They do not cover torn sectors, physical power cuts or failed drives. Keep an independent backup.
- `DEBUG LOADAOF` while a replica is receiving an initial copy ends that copy, and the replica asks for a new one.

## Replication

- When a server starts to follow, clients that wait get `-UNBLOCKED` as in Redis, and stay connected. Redis then closes their connections.
- A bcache server can follow another bcache server or Redis 8.12.2, and Redis 8.2 or later can follow bcache. Other versions of Redis as the leader were not tried.
- A follower needs a `BC_DATABASES` as large as that of its leader. When the leader is Redis, data of modules and functions from before Redis 7.0 cannot be followed. The server says so on the standard error and tries again.
- Redis followers, `SYNC` and `redis-cli --rdb` get a snapshot in the format of Redis from a copy of the process. Four can get one at the same time, and more wait. One that takes nothing for a minute is dropped, but one that reads slowly keeps its place.
- `REPLCONF` does not know `rdb-channel`, `main-ch-client-id` and `compression`. A Redis follower that asks for them goes on without.
- During a full sync bcache replaces the old dataset in memory as it reads the new one. If the transfer breaks, reads and promotion return `LOADING` until a full retry succeeds. Redis can still promote its previous dataset while receiving the file. bcache keeps the last complete snapshot and stages a replacement log beside the current file. Allow disk space for both during the transfer. With AOF or `BC_SAVE`, restarting before publication restores the previous committed log. Without persistence, a restart still needs a new full sync to recover data.
- `min-replicas-to-write` counts followers from the moment they answer. Redis looks once a second.
- `BC_REPLICAOF="10.0.0.1 16380"`, or `replicaof` in a configuration file, makes a server follow another from the start. `REPLICAOF` does the same until the next restart. A name with addresses of both kinds is reached at the first IPv4 one. A follower gives its own `BC_PASSWORD` to the server it follows, or `BC_LINK_USER` and `BC_LINK_PASSWORD` when they are set. That user needs `+psync +replconf +ping` on the other server.
- On a writable follower, `HINCRBY` and `HINCRBYFLOAT` preserve an expired field’s deadline while its deletion is pending on the leader. The increment can return a value that a subsequent `HGET` cannot see.
- Followers are read-only by default and can lag behind the leader. `WAIT` tells how many have caught up. A write that has yet to reach any follower can be lost on failover.
- Outside a cluster, nothing takes over by itself when a server fails: send `REPLICAOF NO ONE` to a follower, and `REPLICAOF` to the others.
- After a short break a follower gets only what it missed, from the last 1 MB of writes or the size in `BC_BACKLOG`. After a longer one, a restart, or a new leader when one of the two is Redis, it gets everything again.
- While it gets everything, a bcache follower answers `-LOADING`.
- A follower with more than 1 GB waiting to be sent to it is dropped, and so is one that is silent for a minute.
- Data on its way between servers is encrypted only with `tls-replication`, and in a cluster with `tls-cluster`.

## Clustering

- Finish or cancel a slot migration and wait for cleanup before manually reassigning its slots. In a test on both servers, reassignment during an import caused a pre-existing key to disappear when cleanup ran.

- Epochs stop at 18446744069414584320. At that value a server cannot raise its epoch or take over slots.

- `BC_CLUSTER` names the file in which a server keeps its name, the other servers, and who holds which slots. It is the `nodes.conf` of Redis, and either server can start from what the other wrote. bcache also starts from a file in which it follows nobody. Redis refuses that one. Without the file a server is new and empty. A file of an earlier bcache is taken over: the names and slots stay, and the other servers are looked for at their port plus 10,000.
- bcache is stricter than Redis with a damaged file. It does not start when either epoch is missing, or when a port or an epoch is no number. Redis starts with what is left.
- bcache and Redis 8.12.2 can be in one cluster, up to 1,000 servers, and lead and follow each other. Members of a mixed cluster from other versions of Redis were not tried.
- `redis-cli --cluster` can `create`, `check`, `info`, `reshard`, `rebalance`, `add-node`, `del-node`, `fix`, and `call`. Cluster clients work as they do with Redis.
- Servers talk to each other over a second port, the first plus 10,000 or `BC_CLUSTER_PORT`, in the protocol of Redis. As there, whoever reaches that port can change the whole cluster, unless `tls-cluster` asks each for a certificate. Nothing on it needs a password, and without `tls-cluster` nothing is encrypted. Then a server with `BC_CLUSTER` does not start until `BC_CLUSTER_PROTECTED=no` says that only trusted hosts reach the port. Redis asks the same with `cluster-bus-port-protected-mode`.
- Followers and `MIGRATE` still use the first port, with `BC_PASSWORD`, or `BC_LINK_USER` and `BC_LINK_PASSWORD`. That user needs `+psync +replconf +ping`. Whoever may use `CLUSTER` can change the cluster.
- A leader that stood still for longer than `BC_CLUSTER_TIMEOUT` answers `CLUSTERDOWN` when it wakes, until it has heard whether it was replaced. That takes 0.5 to 5 seconds. Redis serves at once, and can take a write that is lost when a follower has taken over.
- A follower takes over when most leaders have had no answer from its leader for `BC_CLUSTER_TIMEOUT`, 15,000 milliseconds unless set. That takes the timeout and about 1 to 2 seconds more. A leader without followers is not replaced, and until it is back the whole cluster refuses commands on keys.
- A write is sent to the followers before its client gets an answer, but nobody waits for them to receive it. A write can still be lost when its leader fails, or is cut off from the others, at that moment. `WAIT` makes sure of a follower.
- A leader that starts without data while it has followers waits for one of them to take over, so that they do not copy the empty server.
- The stage reported in a `MIGRATE` connection error can differ between servers. The server answers nobody else while it waits for the other one, for as long as the timeout given, as in Redis.
- `CLUSTER MIGRATION` moves slots between bcache and Redis both ways. The server that gives slots away does not copy its process as Redis does: it sends each key whole, and again when it changes, so a large key that changes often is sent often.
- The receiving server times the final handover from receipt of `STREAM-EOF`. A delay in transit can let the old owner resume writes before the new one takes over.
- `CLUSTER MIGRATION STATUS` names in `last_error` the same states as Redis, but words the cause of a broken connection in its own way. A restart forgets past moves, as in Redis.
- Messages that modules of Redis send to each other are ignored.
- `network-bytes-out` in `CLUSTER SLOT-STATS` counts each reply once, also when it goes to a client in pieces, and `memory-bytes` counts in the way of bcache. Redis also counts what commands inside scripts answer, and counts replies inside `EXEC` twice.
- Not tested: servers on different machines, and more than eight servers.

## Pub/sub

- `PUBLISH` reaches the clients of every server in a cluster, and otherwise those of the server and its followers. `SPUBLISH` reaches those of the servers that hold the channel's slot. The answer counts only clients of the server that was asked, as in Redis.
- A server that another cannot reach at that moment misses the message, and so does one with more than 32 MB waiting to be sent to it.
- Messages are never saved, and a client that is away misses them, as in Redis.

## Inside a Blood program

- Strings, counters, hashes, lists, sets, sorted sets and expiry. Streams, pub/sub, transactions and saving need a server.
- Tasks that share an embedded cache wait for each other, for the length of one call.
- `cached` does not hold others back while it computes: tasks that miss at the same moment all compute.
- A connection to a server is not encrypted, so it needs the plain port, and does not follow the redirects of a cluster.
- When a reply is lost, a call that changes something fails and tells that the server may have carried it out. It is never sent twice.

## Known weak spots

- Single-request performance varies with client count, command and operating system. See [Speed in detail](#speed-in-detail).
- Some data takes more memory than in Redis: dates of fields in hashes of five fields take about 1.5 times as much. A sorted set that grew large and shrank keeps the larger form.
- When the cache is full, `XGROUP CREATE` and `CREATECONSUMER` are refused with `-OOM`, while `SETID`, `DESTROY`, and `DELCONSUMER` work.
- After `SUBSCRIBE` in RESP2, the error for a refused `HIMPORT` or `XGROUP` names the command without its subcommand.
- `XINFO STREAM` takes longer as a stream grows. After trimming, its `radix-tree-nodes` can be a little lower than that of Redis.
- `DBSIZE` counts no key that has lapsed, so once one has, it looks at every key first: about 2 ms for a million keys. Redis counts them until it finds them.
- Memory freed by deleting data is kept for new data, and is not returned to macOS straight away.
- A client that keeps sending after its last reply (to `QUIT` or a protocol error) can lose that reply: after 2 seconds, or sooner when every connection is in use and a new client needs the place.
- A client that stops reading can keep its connection for as long as it likes, so enough of them can keep everyone else out. There are two exceptions, each dropped 10 to 20 seconds after it last takes any data: a client that sent `QUIT` or a protocol error, and one that has finished sending. Those timers start only once the server reaches the end or the offending command. A paused pipeline can delay that indefinitely. Either can also happen to a client that is still reading, but very slowly, and it then loses the rest of its replies. In our tests on one Mac, every client reading 32 KB a second or more got everything. At 24 KB a second most did, but not always, and at 16 KB a second and below replies were lost.
- A waiting client that sent something and then left still counts as waiting, for up to 400 ms. With 128 of those in line, a new client is closed at once. The server checks a full waiting list for abandoned connections at most once per millisecond. A newcomer can be refused if someone left during that same millisecond.
- Time in which the server itself is stopped counts towards the 400 ms, so after a pause a client can be refused just before a place comes free.
- The server notices that a waiting client has left unless more than 1 MB of its later commands is unread. Until then an element can still be handed to it and lost.
- The server yields between commands after producing 512 KiB of replies. It normally pauses a client with at least that much unsent output. When a newcomer needs a place, the server checks up to 16 KiB of buffered commands per paused pipeline. A complete, well-formed RESP pipeline without QUIT stays paused until the reader makes progress or more input arrives. For longer, inline, incomplete or potentially closing pipelines, the server can give one extra turn per 400 ms, up to a target of 4 MiB per client, to reach a possible error or end of input. These thresholds are approximate. The last command can produce a larger reply. The server goes on taking what it sends, up to 256 MB, or with a memory limit up to half of it for all such clients together. A client that sends more than that before it reads gets stuck. Redis goes on until memory runs out. Other clients are still served.
- When another program already listens on every address (`0.0.0.0`) at the same port, bcache starts anyway and takes the connections made to `127.0.0.1`. A program listening on `127.0.0.1` itself is reported as a port in use.
- When macOS runs out of memory for network traffic, bcache keeps the connection and tries again. 192 slow readers got every reply while macOS turned down thousands of requests for memory. On a busy Mac the test of slow readers still fails now and then, for a reason not yet found.
- `EXPIREAT` and `PEXPIREAT` keep absolute dates. Moving the host clock changes the time left. A read checks the deadline against the server’s sampled wall time, even if background cleanup has yet to run. An existing key remains visible at its exact deadline. Assigning a deadline at or before the current time deletes the key immediately. See the [Linux expiry and replay checks](bench/linux/calendar.md).
- Not tested: more than one machine, this version for longer than 20 minutes at a time, or the whole system running out of file descriptors.

[WORK.md](WORK.md) lists the weak spots that are open for work.

## Speed in detail

On 31 December 2026 the [README](README.md#speed) speed runs used one M2 Pro, first through Docker Desktop (LinuxKit 6.5.11 arm64, 10 vCPUs, Debian trixie), then natively on macOS. Both used Blood 0.0.19 and Redis 8.12.2. Redis used jemalloc on Linux and libc on macOS. These are local comparisons on a shared machine. The Linux runs do not qualify a Linux release.

Each command's throughput and p99 are separate medians over five blocks with rotating server order. [The driver](bench/speed.py) starts a fresh server for each pipeline depth and runs SET first, followed by GET, INCR, LPUSH, SADD, HSET and ZADD. SET can include startup effects. It uses 50 TCP connections, one key, 3-byte values, 100,000 requests per command at depth 1 and 1,000,000 at depth 16. Persistence is disabled. The README memory measurements are unchanged from the earlier macOS tests.

Use Redis 8.12.2’s server and benchmark on PATH. On macOS run `python3 bench/speed.py bcache redis` with the normal binary. For Linux follow the [build steps](bench/linux/README.md), then run `python3 bench/speed.py base redis bcache`. In the Linux CSV, `base` is standard bcache and `bcache` is the separate mode 3 io_uring binary. The patch is limited to isolated benchmarks. Neither the optional shared-memory transport nor the macOS parallel writer is active here.

The [independent-client comparison](bench/linux/README.md#linux-measurements) uses a different client, key distribution, value size and latency aggregation. Its percentiles include every measured request across ten randomized blocks. The README tables use redis-benchmark's per-run percentiles.

### Earlier macOS observations

With 20,000 random keys and values of 100 and 1,024 bytes (`-t set,get -r 20000 -d 100` or `-d 1024`, with `-n 150000 -P 1` and `-n 800000 -P 16`; also the median of five alternating runs), bcache handled as many requests as Redis one at a time, within 2%, and 1.16 to 1.42 times as many in batches of 16.

One at a time, the slowest 1% of requests took 0.41 to 0.42 ms or more with one key, against 0.47 to 0.49 ms in Redis. The exception was `SET`, which ran first on each fresh server: 0.94 ms against 0.61, with bcache between 0.50 and 1.06 from run to run. When only `SET` ran, on nine fresh servers each, it took 0.47 ms against 0.52 the first time and 0.41 against 0.47 the second. With 20,000 random keys the slowest 1% took 0.41 to 0.46 ms or more, against 0.47 to 0.56. In batches of 16 they were faster than in Redis too, except for `GET` with random keys and values of 1,024 bytes: 1.12 ms against 0.94.

Short replies wait until each client that asked at the same time was served, up to 64 KB of them, and go out before a command that may take long. So a quick command does not wait for the slow command of a client that comes after it.
