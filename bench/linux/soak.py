"""Long-running, depth-one TCP checks with external memory sampling."""
import os
import shutil
import subprocess
import time
from pathlib import Path

from harness import server
from shards import memory

if not __debug__:
    raise RuntimeError("assertions required")


def siblings(cpu):
    return Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text()


cpus = sorted(os.sched_getaffinity(0))
peer = next(c for c in cpus if siblings(c) != siblings(cpus[0]))
clients = [c for c in cpus if siblings(c) != siblings(peer)][:4]
rate = int(os.getenv("RATE", "60000"))
windows = int(os.getenv("WINDOWS", "32"))
blocks = int(os.getenv("BLOCKS", "3"))
target = windows*4194304
assert 1 <= windows <= 64 and 1 <= blocks <= 10 and 3000 <= rate <= 1000000
assert target/rate <= 3000
print("schedule", rate, windows, blocks, "clients", clients, "server", peer, flush=True)
servers = [("redis", shutil.which("redis-server")), ("bcache", os.environ["BIN"])]
for block in range(blocks):
    seed = 2501+block
    for label, binary in (servers[::-1] if block%2 else servers):
        os.sched_setaffinity(0, {peer})
        with server(binary) as (a, b):
            os.sched_setaffinity(0, set(clients))
            prefix = f"{block} {label}"
            print(prefix, "start", int(time.time()), flush=True)
            started = time.monotonic()
            with subprocess.Popen(["./soak", str(a.port), "1", str(seed), str(a.pid), str(rate)],
                                  env=dict(os.environ, JITTER="1"), stdout=subprocess.PIPE,
                                  text=True) as child:
                try:
                    while True:
                        try:
                            raw, _ = child.communicate(timeout=30)
                            break
                        except subprocess.TimeoutExpired:
                            elapsed = time.monotonic()-started
                            print(prefix, "ram", round(elapsed, 3), *memory(a.pid), flush=True)
                            if elapsed > target/rate+120:
                                raise TimeoutError(prefix)
                finally:
                    if child.poll() is None:
                        child.kill()
                assert child.returncode == 0
            assert b("DBSIZE") == b":65536"
            assert 0 < int(b("TTL user:00000000000")[1:]) <= 3600
            rows = raw.splitlines()
            assert len(rows) == windows+2
            for i, row in enumerate(rows[:-1]):
                name, w, n, *data = row.split()
                assert name == "sample" and int(w) == (i if i < windows else -1)
                assert int(n) == (4194304 if i < windows else target) and len(data) == 18
                print(prefix, row)
            tag, ops, elapsed, cpu = rows[-1].split()
            assert tag == "done" and int(ops) == target and int(cpu) > 0
            assert int(elapsed) >= (target-32)*1000000000//rate
            print(prefix, rows[-1], *memory(a.pid), int(time.time()), flush=True)
