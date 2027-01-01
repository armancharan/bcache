"""Run the same sequence of eight-connection application operations over TCP."""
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


cpus = sorted(os.sched_getaffinity(0))
peer = next(c for c in cpus if siblings(c) != siblings(cpus[0]))
clients = [c for c in cpus if siblings(c) != siblings(peer)][:4]
print("placement", clients, peer, flush=True)
modes = {"bcache": os.environ["BIN"], "redis": shutil.which("redis-server")}
if "CANDIDATE" in os.environ:
    modes["candidate"] = os.environ["CANDIDATE"]
names = ["session", "profile", "listing", "limiter"]
offset = int(os.getenv("SEED", "700"))
for block in range(int(os.getenv("BLOCKS", "7"))):
    seed = offset+block
    rng = random.Random(seed)
    shapes = [(name, depth) for name in names for depth in (1, 16)]
    for name, depth in rng.sample(shapes, len(shapes)):
        for label in rng.sample(list(modes), len(modes)):
            os.sched_setaffinity(0, {peer})
            with server(modes[label]) as (a, b):
                os.sched_setaffinity(0, set(clients))
                raw = subprocess.check_output(
                    ["./flows", str(a.port), str(names.index(name)), str(depth),
                     str(seed), str(a.pid)], timeout=90, text=True)
                ops, elapsed, p50, p99, cpu = map(int, raw.split())
                assert ops == 262144 and elapsed > p99 >= p50 > 0 and cpu > 0
                assert b("DBSIZE") == (b":1" if name == "limiter" else b":65536")
                if name == "limiter":
                    assert b("GET quota") == str(ops).encode()
                key = "quota" if name == "limiter" else "u:00000000"
                ttl = int(b("PTTL "+key)[1:])
                assert ttl == -1 if name == "profile" else 0 < ttl <= 3600000
                rss, pss = memory(a.pid)
                print("flow", seed, name, depth, label, ops, elapsed, p50, p99,
                      cpu, rss, pss, flush=True)
