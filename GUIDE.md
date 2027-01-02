# Guide

Settings, saving, replication and use from Blood. The [README](README.md) shows how to build and start the server.

On Linux, [try a local container and verify recovery](examples/linux/README.md) with Docker and redis-cli.

## How it starts

With no arguments or `BC_*` settings, bcache listens on `127.0.0.1:16380`, uses a 2 GiB memory limit and saves nothing to disk. **A configuration file or command-line settings change those defaults.** Redis-style startup defaults to port 6379, all interfaces, protected mode, no memory limit and scheduled snapshots. Set `bind` explicitly.

Plain connections carry passwords and data in clear text. Treat the TLS implementation as unaudited.

A local start can be silent. Check for `PONG` with `redis-cli -p 16380 PING`. To change just the port while keeping the local defaults, run `BC_PORT=7000 ./bcache`.

Keep both exports from the README for later builds. The build checked here used Blood 0.0.19 and LLVM Clang 21.1.8.

## Settings

To use a Redis configuration file, check the [startup differences](LIMITS.md#starting) first. Options such as `loadmodule` prevent startup. Command-line settings override the file.

```sh
./bcache redis.conf --bind 127.0.0.1 --port 7000 --maxmemory 1gb
```

Use `CONFIG SET` for mutable settings. With a writable configuration file, `CONFIG REWRITE` can save the effective settings, including credentials. File and command-line settings take precedence over corresponding environment variables. Some [Redis settings](LIMITS.md#settings) are accepted only for compatibility.

`BC_MEMORY=512mb` sets a 512 MiB limit. The default policy is `noeviction`. Use `BC_EVICTION=allkeys-lru` to evict approximately least-recently-used keys, or choose another policy from [the list](README.md#features). `BC_CLIENTS=20000` requests room for 20,000 clients, subject to the open-file limit.

`BC_NOTIFY=KEA` enables keyspace and keyevent notifications for the event classes covered by `A`. For example, subscribe to `__keyevent@0__:expired` for expired keys in database 0. Use `CONFIG SET notify-keyspace-events KEA` to enable the same events at runtime.

`BC_PASSWORD` sets the default user’s password. `BC_BIND="127.0.0.1 ::1"` listens on both loopback addresses. In no-argument mode, an external bind requires `BC_PASSWORD` or a `BC_USERS` file that closes unauthenticated default access.

`BC_TLS_PORT` adds a TLS listener. Set `BC_PORT=0` to disable the plain listener. With a server certificate for `localhost`, a trusted client certificate and a TLS-enabled CLI, run the two commands in separate terminals.

```sh
BC_PORT=0 BC_TLS_PORT=6380 BC_TLS_CERT_FILE=server.crt BC_TLS_KEY_FILE=server.key BC_TLS_CA_CERT_FILE=ca.crt ./bcache
redis-cli -h localhost --tls -p 6380 --cacert ca.crt --cert client.crt --key client.key PING
```

Clients must present a trusted certificate by default. `BC_TLS_AUTH_CLIENTS=optional` permits clients without one and validates certificates they present. `no` disables that requirement. Use `BC_TLS_REPLICATION=yes` and `BC_TLS_CLUSTER=yes` with the appropriate certificates for server-to-server traffic. See [encryption limits](LIMITS.md#encryption).

On the plain local server, create a read-only user for keys beginning with `report:`. Replace the example password.

```sh
redis-cli -p 16380 ACL SETUSER reports on '>a-long-password' '~report:*' +@read
```

`BC_USERS=users.acl` loads users at startup. Use `ACL SAVE` to write changes to that file. Without a separate ACL file, `CONFIG REWRITE` can persist users in a server configuration file. Unsaved changes disappear on restart.

## Persistence and shutdown

Choose one log format. Use a separate data directory for each server.

- `BC_SAVE=data.log` keeps a checksummed bcache log. `BC_SYNC` selects the sync policy, `everysec` by default, `always` or `no`. `BC_REWRITE=64mb` sets the minimum size for automatic rewriting. Growth and retry conditions also apply.
- `BC_APPENDONLY=yes` or `appendonly yes` uses Redis-style append-only files in `appendonlydir` by default. Do not combine `BC_SAVE` with `BC_APPENDONLY=yes`. Use `BACKUP` to prepare a backup while the server runs. The bcache log does not support `BACKUP`.

For snapshots in local mode, set `BC_SNAPSHOT=dump.rdb`. `SAVE` runs synchronously. `BGSAVE` starts a background save. The default schedule, `BC_SNAPSHOT_TIMES="3600 1 300 100 60 10000"`, pairs seconds with minimum changes. Set it to an empty string to disable scheduled saves. Startup prefers append-only files or an existing log over a snapshot. A new bcache log can import the snapshot.

Redis 8.12.2 and bcache can read each other’s snapshots and append-only files for supported data. See [format and recovery limits](LIMITS.md#saving-to-disk) before moving files.

On normal shutdown via `SHUTDOWN`, Ctrl-C or SIGTERM, the server can wait up to 10 seconds by default for lagging followers. It finishes pending log writes and saves a complete dataset when snapshots are enabled and scheduled. `SHUTDOWN NOSAVE` skips the final snapshot. A save failure or an unfinished first AOF rewrite can prevent shutdown.

## Replication and clustering

`BC_REPLICAOF="127.0.0.1 6379"` follows a local Redis or bcache server. The initial copy can replace existing data. Replication is asynchronous. Before promoting a follower with `REPLICAOF NO ONE`, stop writes to the old leader and check the replication offsets. See [replication limits](LIMITS.md#replication).

For a disposable local cluster, use three empty directories and a separate node file per server. Start with the local defaults and free ports 7001–7003 and 17001–17003. The example disables cluster bus protection for this loopback test.

```sh
for port in 7001 7002 7003; do
    mkdir "node-$port" || break
    (cd "node-$port" && BC_BIND=127.0.0.1 BC_PORT=$port BC_CLUSTER=$port.conf BC_CLUSTER_PROTECTED=no ../bcache) &
done
```

In another terminal, wait for all three servers to answer `PING`. Run the following commands and confirm the proposed slot assignments.

```sh
redis-cli --cluster create 127.0.0.1:7001 127.0.0.1:7002 127.0.0.1:7003
redis-cli -p 7001 CLUSTER INFO
redis-cli -c -p 7001
```

Wait for `cluster_state:ok` before writing. The cluster bus normally uses the client port plus 10,000. Set `BC_CLUSTER_PORT` to override it. The plain bus has no password. Restrict access to trusted peers and use `BC_TLS_CLUSTER=yes` with certificates to keep bus protection enabled. Redis and bcache can share a cluster. See [cluster differences](LIMITS.md#clustering).

## Debugging

`BC_DEBUG_COMMAND=local` permits local clients to run `DEBUG`. The Lua debugger uses `SCRIPT DEBUG` separately. On the default local server, run `redis-cli -p 16380 --ldb --eval script.lua` with your script.

## Inside a Blood program

Use the following entry point in a Blood package with bcache as a dependency. It keeps its cache in memory.

```blood
namespace demo;

fn main() needs { std.sys.Host } fails { bcache.Error } {
    provide { bcache.Embedded(bcache.Config { memory: 64000000, eviction: .LeastRecent }) } { greet()? }
}

fn greet() needs { bcache.Store, std.sys.Stdio } fails { bcache.Error } {
    bcache.Store.set_for("greeting", "hello", std.time.seconds(60))?
    std.sys.Stdio.eprintln(bcache.Store.get_text("greeting")? ?? "gone")
}
```

For a standalone server with a plain, unauthenticated listener, replace the `provide` line with the following. Adjust the port for your server.

```blood
    provide { bcache.Remote(bcache.Server { host: "127.0.0.1", port: 16380 }) } { greet()? }
```

[Store](src/library/store.blood) covers strings, counters, hashes, lists, sets, sorted sets and expiry. `bcache.Cache` exposes these operations directly to a single owner. JSON helpers and `bcache.cached` use `Store`. Concurrent misses can each compute a value. The remote client uses a plain connection and does not follow cluster redirects. See [response caching, rate limiting and sessions](examples).

For a local example in this checkout, put the program in `demo/main.blood`, add `"demo"` to the members in `workspace.blood` and create `demo/package.blood` with the following contents.

```blood
Package {
    name: "demo"
    src: "."
    entry: "demo.main"
    deps: [Dep { name: "bcache", source: .Path { path: ".." } }]
}
```

From the workspace root, run `blood load .`, `blood check .` and `blood --frozen build --release demo.main -o demo/greet`. Run `./demo/greet` to print `hello`.
