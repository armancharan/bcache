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
pin_all = os.getenv("PIN_ALL") == "1"
jitter = os.getenv("JITTER") == "1"
seed = int(os.getenv("SEED", "0"))
print("pin_all", pin_all, "jitter", jitter, "seed", seed, flush=True)
rates = [int(x) for x in os.getenv("RATES", "").split()]
assert all(3000 <= r <= 1000000 for r in rates)
assert len(set(rates)) == len(rates)
windows = int(os.getenv("WINDOWS", "1"))
assert 1 <= windows <= 64
if windows > 1:
    assert os.getenv("PACED_ONLY") == "1"
for block in range(int(os.getenv("BLOCKS", "7"))):
    rng = random.Random(314+seed+block)
    shapes = [(n, depth, 0) for n in (4, 32) for depth in (1, 16)]
    if os.getenv("PACED_ONLY") == "1":
        assert rates
        shapes.clear()
    shapes += [(32, 1, r) for r in rates]
    for lanes, depth, rate in rng.sample(shapes, len(shapes)):
        for name in rng.sample(list(modes), len(modes)):
            if pin_all:
                # Inherit the server CPU at exec, including helper threads.
                os.sched_setaffinity(0, {peer})
            with server(modes[name]) as (a, b):
                os.sched_setaffinity(0, set(clients))
                os.sched_setaffinity(a.pid, {peer})
                raw = subprocess.check_output(
                    [f"./cache-{lanes}", str(a.port), str(depth), str(seed+block+1), str(a.pid)]
                    + ([str(rate)] if rate else []),
                    timeout=60+(windows*131072//rate if rate else 0), text=True)
                if windows > 1:
                    lines = raw.splitlines()
                    assert len(lines) == windows+1
                    raw = lines[-1]
                    for i, row in enumerate(lines[:-1]):
                        tag, index, lag, service, total = row.split()
                        assert tag == "window" and int(index) == i
                        assert int(total) >= max(int(lag), int(service)) > 0
                        print(tag, block, name, rate, i, lag, service, total, flush=True)
                ops, elapsed, p50, p99, cpu, *schedule = map(int, raw.split())
                assert ops == windows*131072 and elapsed > p99 >= p50 > 0 and cpu > 0
                assert b("DBSIZE") == b":65536"
                assert 0 < int(b("TTL user:00000000000")[1:]) <= 3600
                rss, pss = memory(a.pid)
                if rate:
                    lag99, total50, total99, total999 = schedule
                    assert elapsed >= (ops-(lanes if jitter else 1))*1_000_000_000//rate
                    assert total999 >= total99 >= max(p99, total50, lag99)
                    assert total50 >= p50 and lag99 >= 0
                    print("paced", block, lanes, depth, name, ops, elapsed, p50, p99,
                          cpu, rss, pss, rate, *schedule, flush=True)
                else:
                    assert not schedule
                    print("mixed", block, lanes, depth, name, ops, elapsed, p50, p99,
                          cpu, rss, pss, flush=True)
