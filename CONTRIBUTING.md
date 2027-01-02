# Contributing

1. Pick something from [WORK.md](WORK.md) and [open an issue](https://github.com/armancharan/bcache/issues) saying you are on it.
2. Make the change. `src/commands/commands.blood` has one table with each command's argument count, key positions and flags, and `keyspace` and `connection` in `src/server/dispatch.blood` run it. Sockets live in `src/network/net.blood`. [ARCHITECTURE.md](ARCHITECTURE.md#folders) says what each folder holds.
3. Add the command to `edges` and `command` in `tests/compat_tests.blood`, so that it runs against Redis as well. When bcache should differ from Redis, put the check in `tests/limits_tests.blood` and say why in [LIMITS.md](LIMITS.md).
4. Break your change on purpose once and confirm that a test fails.
5. Build, run `blood test` as [described below](#tests) (`tests/connections_tests.blood` covers the sockets), and update [COMMANDS.md](COMMANDS.md). Take finished work out of `WORK.md`, and update `LIMITS.md` when a limit changes.

A pull request should say what you ran and what you did not. Contributions are accepted under the [Apache License 2.0](LICENSE), and those to `tls/` under the [MIT License](tls/LICENSE).

## Ground rules

- Real Redis is the reference. Match its replies and error text unless a limit makes that impossible.
- A command that fails leaves stored data unchanged.
- One client must not be able to stall the others or make memory grow without a limit. [LIMITS.md](LIMITS.md) lists what many clients together can still do.
- Speed claims come with the command that measured them, the machine, and Redis measured the same way.
- Do not copy Redis source code. Work from its documentation and observed behaviour. The one exception is the Lua interpreter in `lua/`, which comes from Redis 7.2.17 under BSD and MIT terms. Take nothing from later versions.

## Tests

Build `./bcache` first. Run from the workspace root with Redis 8.12.2 and its matching `redis-cli` installed together. Set `BCACHE` to an absolute path because several tests change directories before starting the server. Connection checks use `lsof`. The TLS tests use `openssl` or the executable named by `OPENSSL`. Set `REDIS_TLS_SERVER` to a TLS-enabled Redis server with a matching CLI to include the TLS comparisons.

```sh
export BCACHE="$PWD/bcache"
blood test
# Or select a Redis installation explicitly
REDIS_SERVER=/path/to/redis-server blood test
```

On Linux, check the test environment from the workspace root before a
full run. Use the same unprivileged account and environment for both
commands. Keep Redis 8.12.2 on PATH or export its absolute path in
`REDIS_SERVER`.

```sh
export BCACHE="$PWD/bcache"
python3 bench/linux/preflight.py && blood test
```

The optional check exercises IPv6 loopback, Unix sockets, netcat,
lsof and the port-1 refusal that the suite expects. On Debian install
`netcat-openbsd`, `lsof`, `openssl` and `ca-certificates`. A disposable
Docker test environment can use `--network none --init` with
`--sysctl net.ipv6.conf.lo.disable_ipv6=0`,
`--sysctl net.ipv6.conf.all.disable_ipv6=0` and
`--sysctl net.ipv4.ip_unprivileged_port_start=1024`. These settings
apply inside the test container. The trial image is for running the
server and client, and lacks the full toolchain. Passing the check
does not establish server compatibility or run the optional TLS suite.

The suite includes comparisons with real Redis servers, restart checks and tests of the embedded cache. The [compatibility helper](tests/compat_tests.blood) permits positive remaining lifetimes to differ by up to one second for `TTL` and 1,500 milliseconds for `PTTL`. On a busy Mac the test of slow readers can fail now and then. Passing tests do not establish identical behaviour for every combination of commands, options and data.

From the workspace root, build the [scoreboard](bench/scoreboard/main.blood) to compare selected workloads. Use absolute paths for both servers and the directory containing `redis-cli` and `redis-benchmark`. The scoreboard starts servers in temporary directories.

```sh
blood --frozen build --release scoreboard.main -o scoreboard
BCACHE="$PWD/bcache" OTHER=/path/to/redis-server TOOLS=/path/to/redis/bin ONLY="GET ZADD" ./scoreboard
```

`ONLY` selects case-sensitive prefixes. For example, `GET` also selects `GETEX`. Set `OUT` to write JSON. The scoreboard has 176 workload definitions and does not time every command.

Time the embedded cache separately from the workspace root. This benchmark uses one task and no network.

```sh
blood --frozen build --release embedded.main -o embedded && ./embedded
```
