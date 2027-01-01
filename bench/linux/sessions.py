"""Paired session turnover with a peak resident memory check on Linux."""
import os
from pathlib import Path
import random
import shutil
import subprocess

from harness import server
from shards import memory

if not __debug__:
    raise RuntimeError("assertions required")


def siblings(cpu):
    return Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text()


def run(size, depth, seed, name, binary, clients, peer):
    os.sched_setaffinity(0, {peer})
    with server(binary) as (a, b):
        os.sched_setaffinity(0, set(clients))
        reply = subprocess.check_output(
            ["./flows", str(a.port), "4", str(depth), str(seed), str(a.pid), str(size)],
            timeout=120, text=True)
        n, elapsed, p50, p99, cpu = map(int, reply.split())
        assert n == 262144 and elapsed > p99 >= p50 > 0 and cpu > 0
        assert b("DBSIZE") == b":%d" % size
        info = dict(row.split(b":", 1) for row in b("INFO stats").splitlines() if b":" in row)
        assert int(info[b"evicted_keys"]) == int(info[b"expired_keys"]) == 0
        rss, pss = memory(a.pid)
        status = Path(f"/proc/{a.pid}/status").read_text().splitlines()
        high, = [int(row.split()[1])*1024 for row in status if row.startswith("VmHWM:")]
        # Linux accounts VmHWM and smaps_rollup differently. Retain both.
        print("sessions", seed, size, depth, name, n, elapsed, p50, p99, cpu,
              rss, pss, high, flush=True)


def main():
    cpus = sorted(os.sched_getaffinity(0))
    peer = next(c for c in cpus if siblings(c) != siblings(cpus[0]))
    clients = [c for c in cpus if siblings(c) != siblings(peer)][:4]
    print("placement", clients, peer, flush=True)
    servers = [("bcache", os.environ["BIN"]), ("redis", shutil.which("redis-server"))]
    if "CANDIDATE" in os.environ:
        servers.append(("candidate", os.environ["CANDIDATE"]))
    sizes = [int(x) for x in os.getenv("SIZES", "65536 786432 1048576").split()]
    assert all(0 < x <= 2097152 and x % 128 == 0 for x in sizes)
    shapes = [(size, depth) for size in sizes for depth in (1, 16)]
    for i in range(int(os.getenv("BLOCKS", "7"))):
        seed = int(os.getenv("SEED", "1711"))+i
        rng = random.Random(seed)
        for size, depth in rng.sample(shapes, len(shapes)):
            for name, binary in rng.sample(servers, len(servers)):
                run(size, depth, seed, name, binary, clients, peer)


if __name__ == "__main__":
    main()
