# Server-owned registered reads on Linux

This experiment changes ownership for one trusted launcher and its
forked readers. The server is the sole writer. The launcher registers
up to 256 fixed names in a new private temporary file before starting
the server. An eligible inline PING lets the server claim the file once,
index the names and enable TCP fills. The ordinary event loop replies
immediately. There is no retained PING, deadline, write grant, per-reader
lock or background worker. Closing the launch connection does not revoke
the mapping. The server owns the file for its entire lifetime.

## Lifecycle and limits

The server's main thread takes a process-shared robust pthread mutex
before publishing readiness. It holds it until exit. The launcher checks
the expected owner thread ID once at bind. Every read bounds-checks its
mapping-local handle, takes an atomic 16-byte snapshot and accepts a
present eight-byte value only if the owner word still matches. The
[Linux robust futex exit protocol](https://docs.kernel.org/locking/robust-futex-ABI.html)
marks the lock on owner death. There is no scheduling dependency on a
separate expiry worker.

- A stopped server can serve its last published state indefinitely.
  This is intentional. There is no hung-server timeout. Data TTLs
  remain server-controlled. Commands that cannot safely publish revoke
  entries. Once the data is eligible again, issue an inline PING and
  fetch or replace the value over TCP to repopulate.
- Overlapping reads may see the old or new image. An acknowledged write
  must expose the new value or a miss. No direct writes or server read
  accounting. Use ordinary TCP on a miss against a live server.
- Killing a reader leaves no lock to clean up. Wait for readers to stop
  before detaching. Do not concurrently register, detach or rebind.
- After kernel exit cleanup the old mapping fails closed. A read that
  overlaps death can succeed before cleanup. Never reuse the old file or
  handle. Start a fresh server and bind new handles. The test launcher
  performs these steps explicitly. There is no automatic failover,
  persistence, restoration of lost data or retry of ambiguous writes.
- This is a Linux/glibc ABI experiment. Observing the internal mutex word
  is outside portable pthread semantics. It assumes a shared PID namespace,
  main-thread ownership, a fresh private file of fixed size, a working
  kernel robust list, and intact writable mappings until exit. The
  owner word must never be unlocked or acquired by another thread.
  A damaged robust list or broken mapping can defeat cleanup. The mutex
  does not protect against a malicious local process. Readers have writable
  mappings. The experiment does not qualify other libcs or macOS.

## Measurements

Medians of 25 block means in ns per individual read. The server-owned
reader won all 25 pairs on each configuration.

| Platform | Clock | Server-owned | Ratio |
| --- | ---: | ---: | ---: |
| ARM64 LinuxKit VM on M2 Pro | 18.40 | 2.47 | 7.46× |
| AMD EPYC 9V74, dispatched | 27.31 | 2.43 | 11.26× |
| AMD EPYC 9V74, inline | 33.58 | 3.65 | 9.19× |

The lifecycle test stops a server for 650 ms and verifies a hit, then
checks TCP replacement, deletion and TTL. It verifies an idle hit after
another 1.05 seconds. The server main thread showed no additional
scheduled time in that short interval on any configuration. A reader
exits, another dies by SIGKILL, and a concurrent observer checks binary
values for tearing and ordering during 2,048 acknowledged TCP replacements.
The test also exercises oversized replacements, a pipeline, server death,
reuse refusal, a fresh empty server and stale handles.

[All samples](lifetime.csv) are native loops of 65,536 individually
completed and verified eight-byte reads over a seeded random sequence of
256 warm handles. Each pair uses the same trace and two fresh servers in
shuffled order. Both are the same patched binary. Both populate the
mirror with the same 256 standalone TCP SETs. The baseline uses the
500 ms registered client on a normal mapping. The candidate uses the
server-owned mapping. No batching. Timers exclude startup, registration,
TCP setup, misses, retirement and restart. Compare within a row. The two
x86 atomic load variants ran sequentially. These are per-key costs in
a tight native loop, not application latency or a comparison with Redis.

## Reproduce

Use an isolated checkout at 2375bdd or later, Linux glibc, Blood 0.0.19,
Clang 19 and Python 3 with assertions. Start from the repository root.
The two patches are for this experiment only.

```sh
git apply bench/linux/local-arm64.patch
git apply bench/linux/lifetime.patch
export BLOOD_CC=clang-19 BIN=./bcache PYTHONPATH=bench/local
blood check .
blood --frozen build --release bcache.main -o bcache
clang-19 -O3 -Wall -Werror -I. -pthread -shared -fPIC bench/linux/lifetime.c -o bench/local/client.dylib
python3 bench/local/check_handles.py
python3 bench/linux/lifetime.py
python3 bench/linux/check_lifetime.py
```

On x86-64 add `-mcx16` for both Blood's C compiler and the client,
using the wrapper in [x86.sh](x86.sh). For dispatched loads also add
`-DBC_DISPATCH_LOAD -latomic` to the client. The separate repeated crash
test was added after the [native run](https://github.com/armancharan/bcache/actions/runs/53050398675)
and ran on ARM and both x86 variants in the follow-up. It kills 20 successive servers with unread
TCP replies, waits for exit, checks all handles and rebinds fresh files.
It does not infer how many outstanding commands executed.

## Follow-up on handle validation

A [second native run](https://github.com/armancharan/bcache/actions/runs/53050746105)
used a different CPU. In [these samples](lifetime-bind.csv), both
ownership checks run in shuffled order inside the same session.
The alternate check saves the upper end of the valid handle range at
bind time and checks it against the handle and current mapping base.
It retains the per-read owner check. Apply `bench/linux/lifetime-bind.patch`
after the other two patches to reproduce before compiling the client.
Modes 0, 1 and 2 correspond to clock, bound and original respectively.

| Platform | Clock ns | Original ns | Bound ns | Bound faster |
| --- | ---: | ---: | ---: | ---: |
| ARM64 LinuxKit VM | 18.31 | 2.43 | 2.45 | 8/25 |
| AMD EPYC 7763, dispatched | 30.04 | 2.81 | 2.54 | 25/25 |
| AMD EPYC 7763, inline | 36.19 | 4.03 | 4.15 | 11/25 |

The alternate range check adds state and helped only one configuration,
so the original check remains the primary experiment. Neither approach
reached 2.00 ns. Repeated kills passed on the follow-up build in all
three configurations, 20 per configuration.

For the separate one-producer experiment, see [server-owned direct SETs](lifetime-set.md).
