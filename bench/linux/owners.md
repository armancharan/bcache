# Independent key execution over TCP

Each key has one writer process that also serves all its reads. Even a GET
can update metadata or expire a key. Keeping each table private avoids
sharing this mutable state or passing a request through a proxy. Clients
use the same fixed CRC16 slot ranges on both products. Each worker is a
stock server on a separate port. There is no transparent single endpoint,
online resharding, failover or atomic command across workers. Changing
worker count requires redistributing the data. This is a test of the
architecture, with no change to server defaults.

## Reproduce

In an isolated checkout on Linux with at least four logical CPUs, Blood
0.0.19, Clang 19, Python 3 and Redis 8.12.2 on PATH, run from the root.

```sh
blood check .
blood --frozen build --release bcache.main -o bcache
clang-19 -O3 -Wall -Werror -pthread bench/linux/owners.c -o owners
python3 bench/linux/check_ready.py
python3 bench/linux/shards.py
python3 bench/linux/parallel.py
# Additional placement sweep on a guest with ten logical CPUs
BLOCKS=3 SCALE=1 python3 bench/linux/parallel.py
```

[Native Linux run](https://github.com/armancharan/bcache/actions/runs/52960569944).
The ARM Linux VM has ten vCPUs and shares the Mac host. Compare servers
within a run. Clients compete with servers for CPU. All servers use
loopback, with snapshots and append-only logging disabled.

## What the samples mean

[Timing data](owners.csv) records five randomized blocks on each Linux
host and three more for the ARM placement sweep. Each trial uses 65,536
commands, half GET and half SET. Each caller has its own 12-byte key or
chooses among 16 private keys pseudorandomly. Values are eight bytes.
Each thread opens one persistent socket per owner it needs, warms each
key and waits at a barrier. The timed loop includes routing, sending one
prebuilt RESP command, receiving and verifying the entire reply before
the next request. A separate connection checks final values and key
counts against a Python model. Only setup and verification use pipelines.

Rates are thousands of commands per second from first start to last
finish. Tail times are per-trial percentiles in microseconds. Tables use
medians of trial statistics. With pairing, each server shares one logical
CPU with its fixed-key clients. Other trials use default scheduling.
Main-thread CPU nanoseconds per command include connection setup, warmup
and teardown. Idle figures sample one second after the first 64-client
fixed-key trial per configuration. They exclude background threads and
are too short to establish a CPU guarantee.

[Memory data](footprint.csv) records bytes in fresh processes with one
control connection per worker, after PING and again after loading the
same total number of 16-byte keys with nonnumeric values. Three blocks
alternate server order. Each worker checks DBSIZE, and the driver reads
back three sample values. RSS includes shared pages in every process.
For several workers use summed proportional set size on Linux or physical
footprint on macOS. These two OS-specific metrics differ. Server memory
excludes client pools and kernel socket buffers. On macOS build the
bench/local client.dylib helper and set PYTHONPATH=bench/local for
shards.py. The Mac binary used 16cf1e2, which differs from the tested
Linux source only inside a Linux-specific branch.

## Results

The native runner exposed four AMD EPYC 9V74 vCPUs. With 256 callers
and 16 keys per caller, more owners raised throughput on both servers.
The last two columns show why throughput alone is misleading.

| Workers | bcache k/s | Redis k/s | bcache p99 ms | Redis p99 ms |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 88.3 | 86.3 | 3.01 | 3.20 |
| 2 | 149.2 | 148.1 | 5.50 | 4.01 |
| 4 | 165.1 | 164.4 | 7.30 | 6.53 |

Across all 14 native cases the ratio of median rates ranged from 0.989
to 1.047. The bcache main threads recorded zero additional scheduled
time in the short idle samples. In the separate 256-client fixed-key
ARM placement sweep, bcache scaled from 131.5k/s with one worker to
587.8k/s at eight and 621.3k/s at ten. Redis reached 133.5k, 586.0k
and 574.7k respectively. The last step raised bcache p99 from 0.67 to
1.80 ms. The four-worker ARM result varied substantially across runs.
These shared hosts do not establish a production ranking. Keep the
experiment separate from the product until it shows a repeatable
advantage at equal latency and CPU budget.

For one million keys holding three bytes each, one worker, decimal MB,
the middle columns show RSS. The last columns show executable size after
running strip on copies. Redis used libc on ARM and jemalloc on x86.

| Platform | bcache RAM | Redis RAM | bcache stripped | Redis stripped |
| --- | ---: | ---: | ---: | ---: |
| macOS ARM64 | 72.60 | 75.71 | 5.36 | 3.15 |
| Linux ARM64 | 72.49 | 89.62 | 5.22 | 3.83 |
| Linux x86-64 | 73.77 | 79.47 | 5.81 | 5.29 |

At 32,768 keys with 1,000-byte values ARM Linux used 42.48 MB for
bcache and 41.77 MB for Redis. On x86-64 the million-key bcache PSS
grew from 71.77 to 73.73 MB with four workers. For 32,768 keys with
100-byte values it grew from 10.99 to 14.29 MB.
