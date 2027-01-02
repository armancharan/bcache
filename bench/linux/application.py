"""Matched cache traffic using the hiredis version shipped with Redis."""
import os
from pathlib import Path
import random
import shutil
import subprocess
from harness import server

if not __debug__:
    raise RuntimeError("assertions required")


def siblings(cpu):
    return Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text()


cpus = sorted(os.sched_getaffinity(0))
peer = next(c for c in cpus if siblings(c) != siblings(cpus[0]))
clients = [c for c in cpus if siblings(c) != siblings(peer)][:4]
os.sched_setaffinity(0, set(clients))
print("placement", clients, peer, flush=True)
modes = {"bcache": "./base", "eight": "./bcache", "redis": shutil.which("redis-server")}
for block in range(int(os.getenv("BLOCKS", "5"))):
    rng = random.Random(314 + block)
    for depth in rng.sample([1, 16], 2):
        for name in rng.sample(list(modes), len(modes)):
            with server(modes[name]) as (a, b):
                os.sched_setaffinity(a.pid, {peer})
                raw = subprocess.check_output(
                    ["./cache-client", str(a.port), str(depth), str(block+1)],
                    timeout=60, text=True)
                ops, elapsed, p50, p99 = map(int, raw.split())
                assert ops == 131072 and elapsed > p99 >= p50 > 0
                assert b("DBSIZE") == b":65536"
                assert 0 < int(b("TTL user:00000000000")[1:]) <= 3600
                rss = int(Path(f"/proc/{a.pid}/smaps_rollup").read_text().split("Rss:")[1].split()[0])
                print("application", block, depth, name, ops, elapsed, p50, p99, rss, flush=True)
