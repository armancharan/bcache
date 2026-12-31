# Linux io_uring experiment

Use only in a disposable Linux checkout on private loopback, with
persistence off. The patch targets the fixed short GET/SET traces below.
It retains the existing blocking poll and command executor. In turns
with at least eight ready slots it submits nonblocking receives and/or
sends across sockets, waiting for the batch to complete. No SQPOLL,
background writer or client pipelining. Every operation owns its buffer
through completion. A negative result permits the normal socket path to
retry. A positive partial send preserves only the suffix. An ambiguous
submission aborts the experiment.

Two 512-entry staging arrays cost 140 KiB on arm64, plus kernel ring
storage and two copies for eligible request/reply pairs. Reads are capped
at 128 bytes per socket per round. The patch stages writes before final
connection validation and assumes stable connections. It is unsuitable
for general clients, descriptor churn, TLS, persistence or replication.

## Reproduction

Use Blood 0.0.19, Clang 19, GCC, Python 3, liburing development headers
and a kernel that allows ring creation and deferred task running. Run
from the repository root with assertions enabled, in an isolated
environment where the two benchmark binaries may be created.

```sh
set -e
export BLOOD_CC=clang-19
gcc -O2 -Wall -Werror bench/linux/check.c -luring -o check-ring
./check-ring
gcc -O3 -Wall -Werror -pthread bench/linux/clients.c -o clients
blood check .
blood --frozen build --release bcache.main -o base
git apply --check bench/linux/uring.patch
git apply bench/linux/uring.patch
blood check .
blood --frozen build --release bcache.main -o bcache
git apply -R bench/linux/uring.patch
python3 bench/linux/run.py > modes.jsonl
SEED=499 BLOCKS=6 MODES="base 7/8 7/32 7/64 7/128 7" python3 bench/linux/run.py > widths.jsonl
for n in 256 64; do
  SEED=485 BLOCKS=10 MODES="base 3 7" CLIENTS=$n ROUNDS=$((65536/n)) python3 bench/linux/run.py > "active-$n.jsonl"
  python3 bench/linux/run.py --summary < "active-$n.jsonl"
done
IDLE=1 BLOCKS=4 MODES="base 3 7" python3 bench/linux/run.py > idle.jsonl
python3 bench/linux/run.py --summary < idle.jsonl
```

Base is the ordinary Linux build. Mode 0 runs the patched server with
ring I/O disabled, 1 sends, 2 receives, 3 does both and 7 adds
SINGLE_ISSUER and DEFER_TASKRUN. A slash sets the submission width
(default 512). The driver checks ring presence via /proc and uses a
fresh server per randomized case. Each thread owns a TCP connection,
alternates GET/SET for one distinct 12-byte key with changing 8-byte
values, and validates its own reply before sending again. Each key is
read back at the end. Timing starts when each caller leaves the start
barrier and includes dispatch and validation. Server CPU uses main-thread
schedstat including setup and readback, excluding client and kernel
worker CPU. Idle sampling follows a 150 ms settling period with a control
connection open and the load clients disconnected.

## Linux measurements

Docker Desktop LinuxKit 6.5.11 arm64 VM, 10 vCPUs on one M2 Pro,
Debian trixie, liburing 2.9. Each comparison below used 10 randomized
blocks of 65,536 requests per server. Rates are median thousands per
second. Latency pools all 655,360 samples per row. Each server column
shows rate / p99 µs / p99.9 µs.

| Redis version | Clients | Redis | bcache base | bcache mode 3 |
| --- | ---: | ---: | ---: | ---: |
| 8.0.2 | 64 | 113.3 / 754 / 1252 | 111.0 / 1118 / 1717 | 118.3 / 936 / 1181 |
| 8.0.2 | 256 | 110.4 / 2905 / 5200 | 112.3 / 2667 / 3589 | 119.7 / 2521 / 3266 |
| 8.12.2 | 64 | 112.0 / 756 / 1269 | 111.4 / 1039 / 1293 | 120.3 / 941 / 1182 |
| 8.12.2 | 256 | 110.6 / 2765 / 5154 | 110.0 / 2919 / 5120 | 120.6 / 2534 / 3381 |

[Per-block data](redis.csv) includes elapsed time and individual block
percentiles. To recompute pooled percentiles, keep the full JSONL from
each run. Put each Redis version on PATH separately and run

```sh
redis-server --version
for n in 256 64; do
  SEED=819 MODES="redis base 3" BLOCKS=10 CLIENTS=$n ROUNDS=$((65536/n)) python3 bench/linux/run.py > "redis-$n.jsonl"
  python3 bench/linux/run.py --summary < "redis-$n.jsonl"
done
```

In a separate sweep without Redis at 256 clients, base reached 115.2k
requests/s and 2640 µs p99. Mode 3 reached 121.8k and 2465 µs, mode 7
120.8k and 2486 µs. A repeat with 12 blocks (seed 891) gave 112.2k and
2647 µs for base versus 119.8k and 2477 µs for mode 3. At widths 32
through 512, mode 7 ranged from 119.7k to 121.7k. Width 8 reached 119.1k.

All 12 one-second idle samples showed zero additional main-thread CPU
at measurement resolution. With pauses, pooled p99 rose to 5002 µs
for base and 5255 µs for mode 3. Mode 3 p99.9 was 15007 µs versus 7088
for base. These results do not establish a universal tail improvement
or predict bare-metal or remote-network performance.
