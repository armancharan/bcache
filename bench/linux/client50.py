"""CPU-limited redis-benchmark, multiple TCP connections and seeded random keys."""
import csv
import os
from pathlib import Path
import random
import re
import resource
import shutil
import subprocess
import time
from contextlib import ExitStack

from harness import exchange, frame, ok, server

if not __debug__:
    raise RuntimeError("assertions required")

cpus = sorted(os.sched_getaffinity(0))


def siblings(cpu):
    return Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text()


peer = next(c for c in cpus if siblings(c) != siblings(cpus[0]))
threads = int(os.getenv("CLIENT_THREADS", "1"))
split = os.getenv("CLIENT_SPLIT") == "1"
clients = [c for c in cpus if siblings(c) != siblings(peer)][:threads]
assert 1 <= threads == len(clients)
os.sched_setaffinity(0, set(clients))
print("placement", clients, peer, flush=True)
size = 65536
keys = [f"key:{i:012}".encode() for i in range(size)]
seed = [frame(b"SET", k, b"_"*128) for k in keys]
modes = {"base": "./base", "candidate": "./bcache", "redis": shutil.which("redis-server")}


def calls(a, op):
    m = re.search(rb"cmdstat_" + op.lower().encode() + rb":calls=(\d+),", a("INFO commandstats"))
    return int(m[1]) if m else 0


def client_cpu():
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return used.ru_utime + used.ru_stime


def sample(a, op, depth, block):
    count = 65536 if depth == 1 else 262144
    cmd = [op, "key:__rand_int__"]
    if op == "SET":
        cmd.append("v"*116 + "__rand_int__")
    argv = ["redis-benchmark", "-h", "127.0.0.1", "-p", str(a.port), "-c", "50",
            "-P", str(depth), "-n", str(count), "--csv", "-r", str(size),
            "--seed", str(8391+block)] + cmd
    if threads > 1 and not split:
        argv[1:1] = ["--threads", str(threads)]
    before = calls(a, op)
    sched = Path(f"/proc/{a.pid}/schedstat")
    start = int(sched.read_text().split()[0])
    client = client_cpu()
    if split:
        # Four independent random generators. Include startup and last drain,
        # and keep the slowest per-process p99 separate from a pooled p99.
        assert threads == 4
        with ExitStack() as stack:
            jobs = []
            start_ns = time.monotonic_ns()
            for j, cpu in enumerate(clients):
                args = argv.copy()
                args[args.index("-c")+1] = str(12+j%2)
                args[args.index("--seed")+1] = str(8391+4*block+j)
                job = subprocess.Popen(["taskset", "-c", str(cpu)] + args, text=True,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                stack.callback(job.wait)
                stack.callback(job.kill)
                jobs.append(job)
            outputs = [job.communicate(timeout=45) for job in jobs]
            duration = time.monotonic_ns() - start_ns
            assert all(j.returncode == 0 for j in jobs), outputs
        count *= threads
        output = [o for o, _ in outputs]
    else:
        out = subprocess.run(argv, text=True, capture_output=True, timeout=45, check=True)
        output = [out.stdout]
    client = client_cpu() - client
    used = int(sched.read_text().split()[0]) - start
    reports = [list(csv.reader(o.splitlines())) for o in output]
    assert all(len(rows) == 2 for rows in reports), output
    p99 = max(float(r[1][r[0].index("p99_latency_ms")]) for r in reports)
    rate = count*1e9/duration if split else float(reports[0][1][1])
    actual = calls(a, op) - before
    # Other clients can finish their outstanding batch at the stop boundary.
    assert count <= actual <= count+50*depth, (op, depth, actual, output)
    assert a("DBSIZE") == b":65536"
    assert b"keyspace_misses:0\r\n" in a("INFO stats")
    rss = int(Path(f"/proc/{a.pid}/smaps_rollup").read_text().split("Rss:")[1].split()[0])
    return [actual, round(rate, 2), p99, rss, round(used/actual, 2), round(client*1e9/actual, 2)]


for block in range(int(os.getenv("BLOCKS", "5"))):
    rng = random.Random(2517 + block)
    cases = [(op, depth) for op in ("GET", "SET") for depth in (1, 16, 256)]
    rng.shuffle(cases)
    for mode in rng.sample(list(modes), len(modes)):
        with server(modes[mode]) as (a, b):
            os.sched_setaffinity(a.pid, {peer})
            for off in range(0, size, 256):
                exchange(a, b"".join(seed[off:off+256]), ok*256)
            for op, depth in cases:
                print("client50", block, mode, op, depth, *sample(a, op, depth, block), flush=True)
            assert any(b(("GET", k.decode())).startswith(b"vvvv") for k in keys[:32])
