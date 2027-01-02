# Try bcache on Linux

Start with a disposable cache you can repopulate. This trial uses Docker
on Linux amd64 or arm64, a fresh volume and a Redis client. It publishes
no ports. The build needs network access for Debian packages and the
checksum-verified Blood 0.0.19 compiler. Debian packages can change
between builds.

## Verify a restart

Run from the repository root with a POSIX shell and Docker.

```sh
docker build --target trial -t bcache:trial .
sh examples/linux/recover.sh bcache:trial
```

The script starts a non-root server with an append-only log and
`appendfsync always`. It writes a session, replaces the value, deletes
another key and lets a short lease expire. After a graceful shutdown
it starts a new container on the same volume and checks the value,
absolute deadline, absent keys and database size. It acknowledges
another write, kills the server with SIGKILL and checks recovery again.
A successful run prints both lines.

```text
Graceful replacement preserved the update and deadline. Expired and deleted keys stayed absent.
Recovered acknowledged data after SIGKILL with appendfsync always.
```

The script removes the containers and volume it created on exit.
It does not exercise disk loss, power failure, a restore from backup,
replication or failover.

## Try your own commands

This separate session uses the local defaults, including no persistence.
Start an isolated server, then open the interactive client once it is ready.

```sh
cid=$(docker run -d --network none --read-only --cap-drop ALL bcache:trial)
docker exec -it "$cid" redis-cli -p 16380
```

Try `SET greeting hello EX 60`, `GET greeting` and `TTL greeting`.
Exit the client with `QUIT`. Remove just this disposable server.

```sh
docker stop "$cid"
docker rm "$cid"
```

The separate `server` build target omits redis-cli. Both targets use UID
and GID 10001 and work in /data. Supplying server arguments changes
the [startup defaults](../../GUIDE.md#how-it-starts), including bind
addresses, the port, memory limit and snapshot policy. Set them
explicitly when moving beyond this trial.

## Before moving traffic

Review the [compatibility limits](../../LIMITS.md) and benchmark
your own request mix with the intended persistence and memory policy.
A container ceiling covers more than the data tracked by maxmemory.
Leave room for connections, writes during snapshots and recovery.
Keep Redis serving the original workload during evaluation. Replay
sanitized requests against an isolated copy and compare replies and
expiry behavior before directing any traffic to bcache. A disposable
cache can be discarded on rollback. If writes cannot be regenerated,
first prove a separate restore and reconciliation procedure.
