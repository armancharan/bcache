"""Scale the same validated TCP workload across working set sizes."""
import os
from pathlib import Path
import random
import shutil
import subprocess
import tempfile

from harness import server
from shards import memory

if not __debug__:
    raise RuntimeError("assertions required")


def siblings(cpu):
    return Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text()


def run(program, size, depth, seed, name, binary, clients, peer):
    os.sched_setaffinity(0, {peer})
    with server(binary) as (a, b):
        os.sched_setaffinity(0, set(clients))
        empty = memory(a.pid)
        reply = subprocess.check_output(
            [program, str(a.port), str(depth), str(seed), str(a.pid)], timeout=90, text=True)
        n, elapsed, p50, p99, cpu = map(int, reply.split())
        assert n == 524288 and elapsed > p99 >= p50 > 0 and cpu > 0
        assert b("DBSIZE") == b":%d" % size
        assert 0 < int(b("TTL user:00000000000")[1:]) <= 3600
        rss, pss = memory(a.pid)
        print("capacity", seed, size, depth, name, n, elapsed, p50, p99, cpu,
              *empty, rss, pss, flush=True)


def main():
    cpus = sorted(os.sched_getaffinity(0))
    peer = next(c for c in cpus if siblings(c) != siblings(cpus[0]))
    clients = [c for c in cpus if siblings(c) != siblings(peer)][:4]
    print("placement", clients, peer, flush=True)
    servers = [("bcache", os.environ["BIN"]), ("redis", shutil.which("redis-server"))]
    hiredis = Path(os.environ["HI"])
    with tempfile.TemporaryDirectory() as tmp:
        shapes = []
        for size in (65536, 262144, 1048576, 1310720, 2097152):
            program = Path(tmp)/str(size)
            subprocess.run([os.getenv("CC", "clang-19"), "-O3", "-Wall", "-Wextra",
                            "-Werror", "-pthread", f"-I{hiredis}", f"-DPOPULATION={size}",
                            "-DPERIOD_COMMANDS=524288", str(Path(__file__).with_name("cache_client.c")),
                            str(hiredis/"libhiredis.a"), "-o", program], check=True)
            shapes.extend((program, size, depth) for depth in (1, 16))
        for seed in range(4129, 4136):
            rng = random.Random(seed)
            for program, size, depth in rng.sample(shapes, len(shapes)):
                for name, binary in rng.sample(servers, len(servers)):
                    run(program, size, depth, seed, name, binary, clients, peer)


if __name__ == "__main__":
    main()
