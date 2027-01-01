"""Paired 50-client SET test with fixed quotas, exact replies and peer readback."""
from contextlib import ExitStack
import ctypes as ct
import os
from pathlib import Path
import random
import shutil
import socket
import sys
import time

from cache_mix import peer, rss
from harness import bulk, exchange, frame, ok, server

if not __debug__:
    raise RuntimeError("assertions required")

driver = ct.CDLL("./service.so")
clients = ct.c_uint.in_dll(driver, "service_clients").value
depth = ct.c_uint.in_dll(driver, "service_depth").value
cycle, rounds = 16, 128
paths = {name: "./"+name for name in sys.argv[1:]}
if __name__ == "__main__" and (not paths or len(paths) != len(sys.argv)-1 or "redis" in paths):
    raise ValueError("supply distinct bcache binary names")
paths["redis"] = shutil.which("redis-server")
keys = [f"key:{i:012}".encode() for i in range(65536)]
sweep = "WORKING" in os.environ or "VALUE_BYTES" in os.environ
working = int(os.getenv("WORKING", str(len(keys))))
length = int(os.getenv("VALUE_BYTES", "128"))
if not clients <= working <= len(keys) or length not in (8, 128):
    raise ValueError("expected one or more keys per client and 8 or 128 byte values")
measure = driver.service
measure.restype = ct.c_uint64
measure.argtypes = [ct.POINTER(ct.c_int), ct.c_char_p, ct.c_uint, ct.c_uint,
                    ct.c_uint, ct.POINTER(ct.c_uint64), ct.POINTER(ct.c_uint)]


def prepare(block, expiry, rows=None):
    rng = random.Random(72119 + block)
    ttl = (b"EX", b"3600") if expiry else ()
    values = [b"_"*length]*len(keys)
    seed = [frame(b"SET", k, v, *ttl) for k, v in zip(keys, values)]
    width = len(seed[0])*depth
    data = bytearray()
    # Interleaved disjoint key ranges give an exact final value regardless
    # of server order. Each client repeats a cycle of distinct batches.
    for _ in range(cycle):
        for i in range(clients):
            for _ in range(depth):
                j = rng.randrange(i, working, clients)
                if rows is not None:
                    rows.append(j)
                values[j] = rng.randbytes(length)
                data.extend(frame(b"SET", keys[j], values[j], *ttl))
    assert len(data) == width*clients*cycle and rounds % cycle == 0
    return seed, width, bytes(data), values


def counters(pid):
    stats = dict(line.split(": ") for line in Path(f"/proc/{pid}/io").read_text().splitlines())
    return int(stats["syscr"]), int(stats["syscw"])


def run(binary, seed, width, data, values, expiry):
    with server(binary) as (a, b), ExitStack() as stack:
        os.sched_setaffinity(a.pid, {peer})
        for i in range(0, len(keys), depth):
            exchange(a, b"".join(seed[i:i+depth]), ok*depth)
        fds = (ct.c_int * clients)()
        for i in range(clients):
            s = stack.enter_context(socket.create_connection(("127.0.0.1", a.port), timeout=5))
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.sendall(b"PING\r\n")
            with s.makefile("rb") as stream:
                assert stream.readline() == b"+PONG\r\n"
            fds[i] = s.fileno()
        lat = (ct.c_uint64 * (clients*rounds))()
        mid = (ct.c_uint * clients)()
        sched = Path(f"/proc/{a.pid}/schedstat")
        idle = int(sched.read_text().split()[0])
        time.sleep(0.25)
        idle = int(sched.read_text().split()[0]) - idle
        reads, writes = counters(a.pid)
        start = int(sched.read_text().split()[0])
        client = time.thread_time_ns()
        elapsed = measure(fds, data, width, cycle, rounds, lat, mid)
        client = time.thread_time_ns()-client
        cpu = int(sched.read_text().split()[0])-start
        end_reads, end_writes = counters(a.pid)
        assert elapsed and all(lat) and sum(mid) == clients*rounds//2
        memory = rss(a.pid)
        count = clients*depth*rounds
        assert f"cmdstat_set:calls={len(keys)+count},".encode() in b("INFO commandstats")
        assert b("DBSIZE") == b":65536"
        for i in range(0, len(keys), 128):
            exchange(b, b"".join(frame(b"GET", k) for k in keys[i:i+128]),
                     b"".join(map(bulk, values[i:i+128])))
        for k in keys[::4096]:
            ttl = int(b(("TTL", k.decode()))[1:])
            assert (0 < ttl <= 3600) if expiry else ttl == -1
        times = sorted(lat)
        return (count, elapsed, times[len(times)*99//100], times[-1], min(mid), max(mid),
                memory, cpu, end_reads-reads, end_writes-writes, idle, client)


if __name__ == "__main__":
    for block in range(int(os.getenv("BLOCKS", "5"))):
        rng = random.Random(9243+block)
        for expiry in rng.sample([False, True], 2):
            data = prepare(block, expiry)
            for name in rng.sample(list(paths), len(paths)):
                result = run(paths[name], *data, expiry)
                if sweep:
                    print("working", block, name, working, length, int(expiry), *result, flush=True)
                else:
                    print("quota", block, name, int(expiry), *result[:-1], flush=True)
