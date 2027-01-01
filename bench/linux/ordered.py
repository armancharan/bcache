"""Static owners, one outstanding owner-local batch per logical client."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import ctypes as ct
import os
from pathlib import Path
import random
import re
import socket
import threading
import time

from shards import exchange, memory, route, workers

if not __debug__:
    raise RuntimeError("assertions required")

driver = ct.CDLL("./service.so")
clients = ct.c_uint.in_dll(driver, "service_clients").value
depth = ct.c_uint.in_dll(driver, "service_depth").value
measure = driver.service_ordered
measure.restype = ct.c_uint64
measure.argtypes = [ct.POINTER(ct.c_int), ct.c_char_p, ct.c_uint, ct.c_uint, ct.c_uint,
                    ct.POINTER(ct.c_uint64), ct.POINTER(ct.c_uint), ct.c_uint, ct.c_uint,
                    ct.c_uint, ct.c_int]


def frame(*args):
    return b"*%d\r\n" % len(args) + b"".join(b"$%d\r\n" % len(a)+a+b"\r\n" for a in args)


def owner(keys, count):
    # Validate the complete operation before writing a byte to any worker.
    choices = {route(k, count) for k in keys}
    if len(choices) != 1:
        raise ValueError("operation requires one owner")
    return choices.pop()


def layout():
    cpus = sorted(os.sched_getaffinity(0))
    groups = {}
    for i in cpus:
        group = Path(f"/sys/devices/system/cpu/cpu{i}/topology/thread_siblings_list").read_text()
        groups.setdefault(group, []).append(i)
    assert len(cpus) >= 4
    return sorted(cpus, key=lambda i: next(g.index(i) for g in groups.values() if i in g))


keys = [b"key:%012d" % i for i in range(65536)]
buckets = [[[] for _ in range(4)] for _ in range(clients)]
local = [[] for _ in range(clients)]
positions = [0]*4
for i, k in enumerate(keys):
    slot = route(k, 4)
    buckets[i % clients][slot].append(i)
    # Split each slot range across its assigned clients without dropping
    # keys. With 50 clients two ranges have 13 clients and two have 12.
    local[slot+4*positions[slot]].append(i)
    positions[slot] = (positions[slot]+1) % len(range(slot, clients, 4))


def trace(block, width, expiry, pattern):
    rng = random.Random(51209+block)
    cycle, rounds = (16, 128) if width == depth else (256, 1024)
    ttl = (b"EX", b"3600") if expiry else ()
    values = [b"_"*128]*len(keys)
    seed = [frame(b"SET", k, v, *ttl) for k, v in zip(keys, values)]
    buf = bytearray()
    owners = []
    for j in range(cycle):
        for i in range(clients):
            # Rotate through the four slot ranges. Every client changes
            # owner between consecutive batches in the balanced 2-worker run.
            bucket = ((0, 2, 1, 0) if pattern == "skew" else (0, 2, 1, 3))[(j+i) % 4]
            pool = local[i] if pattern == "local" else buckets[i][bucket]
            group = [rng.choice(pool) for _ in range(width)]
            owners.append(owner((keys[q] for q in group), 4))
            for q in group:
                values[q] = rng.randbytes(128)
                buf.extend(frame(b"SET", keys[q], values[q], *ttl))
    size = len(seed[0])*width
    assert len(buf) == size*clients*cycle and rounds % cycle == 0
    return seed, bytes(buf), values, owners, size, cycle, rounds


def cpu(entries):
    return [int(Path(f"/proc/{pid}/schedstat").read_text().split()[0]) for pid, _, _ in entries]


def calls(sock):
    sock.sendall(frame(b"INFO", b"commandstats"))
    with sock.makefile("rb") as stream:
        line = stream.readline()
        assert line.startswith(b"$")
        info = stream.read(int(line[1:])+2)
    return int(re.search(rb"cmdstat_set:calls=(\d+),", info)[1])


def run(binary, count, cpus, width, expiry, data):
    seed, buf, values, owners, size, cycle, rounds = data
    assigned = [o*count//4 for o in owners]
    parts = [[] for _ in range(count)]
    for i, k in enumerate(keys):
        parts[route(k, count)].append(i)
    with workers(binary, count) as entries, ExitStack() as stack:
        for j, (pid, _, s) in enumerate(entries):
            os.sched_setaffinity(pid, {cpus[j]})
            for start in range(0, len(parts[j]), depth):
                idx = parts[j][start:start+depth]
                exchange(s, b"".join(seed[i] for i in idx), b"+OK\r\n"*len(idx))
        sockets = {}
        fds = (ct.c_int * len(owners))()
        for b, j in enumerate(assigned):
            key = (b % clients, j)
            if key not in sockets:
                sock = stack.enter_context(socket.create_connection(("127.0.0.1", entries[j][1]), 5))
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                exchange(sock, b"PING\r\n", b"+PONG\r\n")
                sockets[key] = sock.fileno()
            fds[b] = sockets[key]
        lat = (ct.c_uint64 * (clients*rounds))()
        mid = (ct.c_uint * clients)()
        threads = 2
        barrier = threading.Barrier(threads, timeout=10)

        def drive(i):
            os.sched_setaffinity(0, {cpus[-threads+i]})
            barrier.wait()
            begin = time.monotonic_ns()
            start_cpu = time.thread_time_ns()
            took = measure(fds, buf, size, cycle, rounds, lat, mid,
                           i*clients//threads, (i+1)*clients//threads, width, 1)
            end = time.monotonic_ns()
            assert took > 0
            return begin, end, time.thread_time_ns()-start_cpu

        with ThreadPoolExecutor(threads) as pool:
            start = cpu(entries)
            times = list(pool.map(drive, range(threads)))
            used = [a-b for a, b in zip(cpu(entries), start)]
        elapsed = max(t[1] for t in times)-min(t[0] for t in times)
        assert all(lat) and sum(mid) == clients*rounds//2
        rss, pss = map(sum, zip(*(memory(pid) for pid, _, _ in entries)))
        for j, (_, _, s) in enumerate(entries):
            assert calls(s) == len(parts[j]) + assigned.count(j)*width*(rounds//cycle)
            exchange(s, b"DBSIZE\r\n", b":%d\r\n" % len(parts[j]))
            for start in range(0, len(parts[j]), 128):
                idx = parts[j][start:start+128]
                exchange(s, b"".join(frame(b"GET", keys[q]) for q in idx),
                         b"".join(b"$128\r\n"+values[q]+b"\r\n" for q in idx))
            with s.makefile("rb") as stream:
                for q in parts[j][::4096]:
                    s.sendall(frame(b"TTL", keys[q]))
                    val = stream.readline()
                    assert val.startswith(b":")
                    assert 0 < int(val[1:]) <= 3600 if expiry else int(val[1:]) == -1
        return (clients*rounds*width, elapsed, sorted(lat)[len(lat)*99//100],
                sum(used), max(used), sum(t[2] for t in times), rss, pss, len(sockets))


if __name__ == "__main__":
    cpus = layout()
    counts = [1, 2, 4] if len(cpus) >= 6 else [1, 2]
    print("placement", cpus[:max(counts)], cpus[-2:], flush=True)
    for block in range(int(os.getenv("BLOCKS", "5"))):
        rng = random.Random(20931+block)
        cases = [(depth, 0, "rotate"), (depth, 1, "rotate"), (depth, 0, "skew"),
                 (1, 0, "rotate"), (depth, 0, "local"), (depth, 1, "local"),
                 (1, 0, "local")]
        rng.shuffle(cases)
        for width, expiry, pattern in cases:
            data = trace(block, width, expiry, pattern)
            for count in rng.sample(counts, len(counts)):
                for name in rng.sample(["bcache", "redis"], 2):
                    print("ordered", block, name, count, width, expiry, pattern,
                          *run(name, count, cpus, width, expiry, data), flush=True)
