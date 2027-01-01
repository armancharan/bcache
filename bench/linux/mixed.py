"""Mixed cache traffic. Keep the number of commands and the dataset fixed."""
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
os.sched_setaffinity(0, set(clients))
print("placement", clients, peer, flush=True)
modes = {"bcache": os.environ["BIN"], "redis": shutil.which("redis-server")}
if "CANDIDATE" in os.environ:
    modes["candidate"] = os.environ["CANDIDATE"]
for block in range(int(os.getenv("BLOCKS", "7"))):
    rng = random.Random(314+block)
    shapes = [(n, depth) for n in (4, 32) for depth in (1, 16)]
    for lanes, depth in rng.sample(shapes, len(shapes)):
        for name in rng.sample(list(modes), len(modes)):
            with server(modes[name]) as (a, b):
                os.sched_setaffinity(a.pid, {peer})
                raw = subprocess.check_output(
                    [f"./cache-{lanes}", str(a.port), str(depth), str(block+1), str(a.pid)],
                    timeout=60, text=True)
                ops, elapsed, p50, p99, cpu = map(int, raw.split())
                assert ops == 131072 and elapsed > p99 >= p50 > 0 and cpu > 0
                assert b("DBSIZE") == b":65536"
                assert 0 < int(b("TTL user:00000000000")[1:]) <= 3600
                rss, pss = memory(a.pid)
                print("mixed", block, lanes, depth, name, ops, elapsed, p50, p99,
                      cpu, rss, pss, flush=True)
