# Does the session cache still fit after repeated turnover?

Yes, for twelve refill windows on this host. At the same 320 MiB
server limit, bcache peaked near 193 MiB and Redis near 301 MiB.
That is about 36% less peak memory across these runs. Both servers
kept up with 48,000 scheduled operations per second.

The [original single-window trials](../pinned/rc2/README.md) left open
whether old allocations would accumulate. Here each process loaded
1,000,064 sessions once. Across twelve windows it handled 25,165,824
timed operations including 3,145,728 replacements under new keys.
Each window took about 44 seconds. Full readback and deadline setup
between windows give the server time to catch up. This is neither
uninterrupted peak traffic nor a long-term memory bound.

## Results

[Linux x86-64 run](https://github.com/armancharan/bcache/actions/runs/53313771211)
on one hosted Xeon Platinum 8370C. Each row covers one server lifetime.
Peak is the server cgroup's memory.peak with swap disabled. Latency
includes client scheduling lag. The two latency columns summarise
twelve separate window p99s in microseconds.

| Server | Cap MiB | Seed | Peak MiB | Median p99 | Worst p99 |
|---|---:|---:|---:|---:|---:|
| bcache | 320 | 8751 | 193.25 | 152 | 168 |
| Redis | 320 | 8751 | 300.85 | 167 | 640 |
| bcache | 224 | 8751 | 193.16 | 150 | 153 |
| Redis | 320 | 8752 | 301.54 | 163 | 636 |
| bcache | 320 | 8752 | 193.18 | 147 | 157 |
| bcache | 224 | 8752 | 193.13 | 144 | 148 |

Both Redis maxima occurred in the first window, with scheduling lag
p99 above 470 µs and service p99 below 108 µs. The worst windows do
not establish a sustained fourfold latency advantage. Only bcache ran
at 224 MiB here because Redis had already failed the short trial at
that limit. No safe deployment limit follows from these observations.

## Checks

Eight connections use loopback TCP, each owning a separate key range.
Each window schedules 2,097,152 individual requests. Every eighth
request replaces an expired key with a new generation, targeting the
same 262,144 positions each round. Other requests refresh, update or
miss. Persistence and application eviction are off. The client checks
every reply, then every live value, every previous generation retired
in that round, the population, cumulative expiry count and zero
evictions. It checks absolute expiry within two seconds of the expected
client-side deadline to allow for scheduling and batching.

The [client patch](client.patch) applies only to a scratch copy. The
[bcache executable](binary) is identified by its SHA-256 and matches
the corrected build from a54aa96. Redis 8.12.2 used jemalloc 5.3.0.
Run the archive check from the repository root.

```sh
python3 bench/linux/cycles/report.py
```

## Repeat on a disposable Linux host

Use Docker with cgroup v2, CPUs 0–2 available, Clang 19, a built
bcache at ./bcache and a built Redis 8.12.2 tree at REDIS_SRC.
The image tag can change. The first line of the [log](cycles) records
the image ID. The following Bash commands leave a fresh temporary
directory with your binaries, client source and results.

```bash
set -euo pipefail
root=$PWD
trial=$(mktemp -d)
echo "$trial"
mkdir -p "$trial/bench/linux" "$trial/bin"
cp bench/linux/{flows.c,session_cap.py} "$trial/bench/linux/"
cp ./bcache "$REDIS_SRC/src/redis-server" "$trial/bin/"
hi=$(realpath "$REDIS_SRC/deps/hiredis")
cd "$trial"
git apply "$root/bench/linux/cycles/client.patch"
clang-19 -O3 -Wall -Wextra -Werror -pthread -I"$hi" bench/linux/flows.c "$hi/libhiredis.a" -o bin/flows
sha256sum bin/* > SHA256SUMS
docker pull debian:trixie-slim
python3 bench/linux/session_cap.py | tee results
sha256sum -c SHA256SUMS
python3 "$root/bench/linux/cycles/report.py" results
```
