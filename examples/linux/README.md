# Try bcache on Linux

Start with a disposable cache you can repopulate. This trial uses Docker
on Linux amd64 or arm64, a fresh volume and a Redis client. It publishes
no ports. The build needs network access for Debian packages and the
checksum-verified Blood 0.0.19 compiler. Debian packages can change
between builds.

The Docker trial builds from your checkout. Its executable can differ
from the [Linux performance build](../../bench/linux/pinned/rc2/runtime/README.md)
even at the same source revision. The measured executable requires
GLIBC_2.38 symbols missing from Ubuntu 22.04 and Debian 12. The trial
image provides its own runtime libraries.

## Reproduce the measured x86-64 executable

For the [RC2 measurements](../../bench/linux/pinned/rc2/README.md),
use this separate rehearsal on a disposable Ubuntu 24.04 x86-64 host.
It checks the SHA-256 of the executable before packaging it and again
inside Docker before testing recovery. A mismatch stops the trial.
Four Linux compatibility tests still fail. This is an evaluation build.

Use a trusted checkout containing commit
`a54aa96fa2961efe47c3e11e443e86cc7eb5d88d`. The script extracts that
revision into a temporary directory, ignoring local edits and later
server changes. A shallow clone may lack the commit. Use a host with
Docker, Git, Bash, curl, GNU build tools, Clang 19 and LLD available.
The temporary directory must allow execution. From the repository root
run

```sh
bash examples/linux/reproduce-rc2.sh
```

The script downloads and checks Blood 0.0.19. It uses the runtime
and trial stages from that revision with the verified server binary.
Expect both digest checks and the two recovery messages below. The
script removes the temporary directory. Docker can retain an untagged
image and cached layers. See the [verified tool versions and runtime
limits](../../bench/linux/pinned/rc2/runtime/README.md).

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
