# How bcache is built

One event loop runs commands on a single thread. The server can fork background workers for persistence, replication and debugging. Socket code lives in `bcache.net` (`net.blood` and `address.blood`). `bcache.secure` in `secure.blood` connects that code to the TLS library. Most server code shares the `bcache` namespace. The C sources in `lua/` provide Lua and its interface to Blood.

## Folders

The server is in `src/`. File names are unique, so this page leaves the folders out.

| `src/` | Holds |
|---|---|
| `server` | The loop, the path of a command, clients, transactions, blocking, shutdown |
| `network` | Sockets, addresses and encrypted connections |
| `commands` | What each command takes, which words are keys, and what `COMMAND` says |
| `keyspace` | Keys and their table, databases, the memory count, eviction, `SCAN`, `SORT`, `COPY` |
| `texts` | Strings, counters, bitmaps, HyperLogLog |
| `collections` | Hashes, sets, lists, sorted sets, arrays, places on a map |
| `streams`, `vectors` | Streams, and vector sets |
| `scripts` | Lua scripts, functions and the debugger |
| `messages` | Pub/sub, key change notifications, client-side caching |
| `persistence` | Effects of commands, the log, append-only files, snapshots, backups |
| `replication`, `cluster` | Followers, and servers that share the keys |
| `access`, `settings` | Users and their rights, and configuration |
| `observe` | `INFO`, `SLOWLOG`, `LATENCY`, `MONITOR`, `DEBUG` |
| `library` | The cache inside a Blood program |

Beside it are `tests/`, `examples/`, `bench/`, `lua/` for the Lua interpreter in C, and `tls/` for the TLS library.

## A command, from the socket to the reply

1. `turns` in `main.blood` is the loop. It asks `net.blood` for the next connection with input; when there is none, `between_inputs` does the work between rounds: saving, followers, the cluster, keys that lapsed. `serve_client` takes over what the connection keeps about its client, runs its commands and gives it back.
2. In `dispatch.blood`, `batch` uses `read_framed` for RESP or `read_typed` for inline commands. For each command, `run` calls `serve` in `main.blood`. The buffer `d` holds the bytes, `a` holds word boundaries and `n` counts the words. Use `arg(d, a, i)` to read word `i`.
3. `serve` looks the name up in the table in `commands.blood`, then decides whether the command may run: number of words, user, cluster slot, follower, loading, memory, transaction.
4. In `dispatch.blood`, `connection` handles commands without keys and `keyspace` handles commands with keys. Each dispatches by name to the code that implements the command.
5. Most handlers append replies to `out`. A blocking command uses `wait_for` and `WaitReason` in `blocking.blood` to record what must happen before it can finish. Some `CLIENT`, `CONFIG` and `DEBUG` operations need the event loop. They leave a `Query` in `s.asks`. After the batch, `main.blood` calls `answer_asks` in `clients.blood` to handle the deferred work.
6. After the command, `serve` tells whoever has to know: the log and followers, subscribers to key changes, clients that cache, clients that wait.
7. `net.blood` sends `out`, through `secure.blood` when the connection is encrypted. Short replies of one round go out together at its end, or before a command that is not marked `brief` in `commands.blood`. While a log is kept, replies wait until the changes of the round are written, and `net.blood` notes which connections have any.

## Where the data lives

Everything hangs on `State` in `main.blood`. Its field `k`, the `Keyspace`, is the data; the other fields are the parts around it, such as `b` for blocking and `r` for replication.

- `table.blood` finds a key. Its row says where the name stands, and the value when that is text. Dates on which keys lapse stand beside the rows, only as far as some key has one. `table_pages.blood` keeps those names and values together on shared pages, and moves what is left of a page once a quarter of it has gone.
- Any other value stands in a list of its kind in `Keyspace`, and the row holds its place there. `open<Lists>(..)` and its kin look up a key, check its kind and give that place as an `At`.
- Small hashes, sets, lists and sorted sets are one packed run of bytes (`pack.blood`), and share pages as names do. Sets of whole numbers hold the numbers alone, in order (`numbers.blood`). Lists have items that can be read from either end (`list_items.blood`), and a larger list gets a chain of blocks.
- A larger hash or set is a `Members` (`members.blood`): rows in no order, names and values on shared pages, and slots that find a row by the hash of its name.
- A larger sorted set is a `Ranking` (`ranking.blood`): its members lie in order in small leaves, scores beside names, and slots find the leaf of a name. Groups of leaves know how many members they have, which gives ranks.
- The server keeps expiry dates in Unix milliseconds. It compares them with the wall time sampled for the command, including a whole transaction or script. Only the wait for the next timer uses the monotonic clock. During AOF replay, a zero time lets later entries extend or remove an earlier deadline before expiry runs. Embedded callers supply their own clock.
- Dates of fields and members stand beside their hash or set in a column, and in one queue with the earliest on top (`hash_dates.blood`).
- `s.k.used` counts the memory. It is changed in `memory.blood` alone.
- `s.k.dirty` counts changes to texts, dates and whole keys, `s.k.edits` changes inside collections. That is how the server knows that a command changed something.
- The other numbered databases are put away in `shelves.blood`; the current one lies open in `Keyspace`.

## How a write reaches others

- **The effect.** `effects.blood` turns each change into commands that do the same whenever they are run: `EXPIRE` becomes a date, `SPOP` becomes the members that left. They gather in `s.fx.out`.
- **The log and followers.** Between two rounds `tend` in `save.blood` writes the effects to the log, and `share` in `replication.blood` sends them to followers and keeps the latest in a ring, for one that was away for a moment. Followers run them as commands.
- **The cluster.** Leaders do not share writes: each has its own slots, and `elsewhere` in `cluster.blood` sends clients to the right one. A leader's followers get its writes as above. The bus (`cluster_bus.blood`) carries who is alive, who has which slot, and pub/sub messages. When slots move, `cluster_export.blood` sends their keys, and again those that changed meanwhile, and `cluster_import.blood` takes them in. `cluster_tasks.blood` holds what both know about the move, and `cluster_migration.blood` answers the commands about it.

## Saving

| What | Setting | File |
|---|---|---|
| A log of records with checksums | `BC_SAVE` | `save.blood`; `rewrite.blood` makes it smaller, a piece between every two rounds |
| The append-only files of Redis | `appendonly` | `aof.blood`; a copy of the process writes a new base file |
| Snapshots in the format of Redis | `BC_SNAPSHOT` | `snapshot.blood`; a copy of the process writes them |

`snapshot_write.blood` writes one value and `snapshot_read.blood` reads one, by turning it into the commands that make it. `DUMP`, `RESTORE` and a follower's first copy use them too.

## Which file to open

| To change | In `src/` | Open |
|---|---|---|
| Command arity, keys and flags | `commands` | `commands.blood`, `subcommands.blood`, `command_keys.blood`, `command_rules.blood` |
| Command descriptions and key specifications | `commands` | `manual_table.blood`, `manual.blood` |
| Texts and counters | `texts` | `texts.blood`, `conditions.blood`, `floats.blood`, `bitmaps.blood`, `bitfields.blood` |
| Key lifetimes | `keyspace` `collections` | `keys.blood`, `hash_dates.blood`, `hash_expiry.blood` |
| Hashes and sets | `collections` | `hashes.blood`, `sets.blood`, `numbers.blood`, `members.blood`; dates of fields in `hash_dates.blood` and `hash_expiry.blood` |
| Lists, sorted sets, arrays | `collections` | `lists.blood`, `list_items.blood`, `zsets.blood`, `ranking.blood`, `zset_combine.blood`, `arrays.blood` |
| Transactions | `server` | `multi.blood` |
| Places, sorting, scanning, copying | `collections` `keyspace` | `geo.blood`, `sort.blood`, `scan.blood`, `copy.blood` |
| HyperLogLog | `texts` | `hyperloglog.blood` |
| Streams | `streams` | `stream_commands.blood` for words and replies, `streams.blood` for the entries |
| Vectors | `vectors` | `vector_commands.blood`, `vectors.blood` |
| Key change messages, pub/sub, client caching | `messages` | `news.blood`, `pubsub.blood`, `tracking.blood` |
| Scripts and functions | `scripts` | `scripts.blood`, `functions.blood`, `lua/glue.c` |
| Users and rights | `access` | `access.blood`, `access_table.blood` |
| Settings | `settings` | `settings.blood`, `config.blood`, `config_rewrite.blood`, `start.blood` |
| Client management and memory reports | `server` `keyspace` | `clients.blood`, `client_limits.blood`, `memory_command.blood` |
| What goes when memory is full | `keyspace` | `eviction.blood` |
| `INFO`, `SLOWLOG`, `LATENCY`, `MONITOR` | `observe` | `figures.blood`, `observe.blood` |
| `DEBUG` and the Lua debugger | `observe` `scripts` | `debug.blood`, `debugger.blood` |
| Shutdown and failover, `BACKUP`, `BLESS` | `server` `persistence` `keyspace` | `closing.blood`, `backup.blood`, `bless.blood` |
| Sockets | `network` | `net.blood` |
| Encrypted connections | `network` | `secure.blood` for what bcache does with them, `tls/` for the protocol, which is Blood's own library, extended |
| The cache inside your own program | `library` | `embedded.blood`, `remote.blood`, `store.blood` |

## Tests

The comparison tests send the same commands to bcache and Redis. `tests/compat_tests.blood` checks replies with command-specific equivalence rules, including tolerances for positive `TTL` and `PTTL` values. Other tests run the two servers as leader and follower or load files written by the other server. Set `BCACHE` and `REDIS_SERVER` to select the executables. See `tests/limits_tests.blood` for examples of intentional differences and [LIMITS.md](LIMITS.md) for known limitations.
