"""Compare byte-checked GET and MGET traces with a single TCP client."""
import ctypes as ct
import os
from pathlib import Path
import random
import shutil
import socket
import struct

from harness import bulk, exchange, frame, key, ok, server
from shards import memory

if not __debug__:
    raise RuntimeError("assertions required")
lib = ct.CDLL("./read_trace.so")
lib.trace.restype = ct.c_uint64
cpus = sorted(os.sched_getaffinity(0))


def siblings(cpu):
    return Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text()


peer = next(c for c in cpus if siblings(c) != siblings(cpus[0]))
os.sched_setaffinity(0, {cpus[0]})
print("placement", cpus[0], peer, flush=True)
modes = {name: "./"+name for name in os.getenv("BUILDS", "bcache").split()}
modes["redis"] = shutil.which("redis-server")
count = int(os.getenv("BATCHES", "2048"))
size = 32768
names = [key(i) for i in range(size)]
names.append(b"absent")
for seed in range(int(os.getenv("BLOCKS", "7"))):
    rng = random.Random(seed+int(os.getenv("OFFSET", "817")))
    for length in rng.sample([8, 128, 384, 1024], 4):
        values = [rng.randbytes(length) for _ in range(size)]
        setup = [frame(b"SET", k, v, b"EX", b"3600") for k, v in zip(names, values)]
        replies = list(map(bulk, values))+[b"$-1\r\n"]
        traces = {}
        for width in rng.sample([1, 8, 32], 3):
            req, rep = [], []
            for _ in range(count*32//width):
                ids = [rng.randrange(size) for _ in range(width)]
                if width > 1:
                    ids[-1], ids[-2] = size, ids[0]
                    rep.append(b"*%d\r\n" % width)
                req.append(frame(b"GET" if width == 1 else b"MGET", *(names[i] for i in ids)))
                rep.extend(replies[i] for i in ids)
            traces[width] = b"".join(req), b"".join(rep)
        for label in rng.sample(list(modes), len(modes)):
            with server(modes[label]) as (a, b):
                os.sched_setaffinity(a.pid, {peer})
                a.socket.setblocking(True)
                a.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                for opt in (socket.SO_RCVTIMEO, socket.SO_SNDTIMEO):
                    a.socket.setsockopt(socket.SOL_SOCKET, opt, struct.pack("ll", 5, 0))
                for off in range(0, size, 128):
                    exchange(a, b"".join(setup[off:off+128]), ok*128)
                stats = Path(f"/proc/{a.pid}/schedstat")
                for width, (req, rep) in traces.items():
                    assert len(req) % count == len(rep) % count == 0
                    lat = (ct.c_uint64*count)()
                    args = a.socket.fileno(), req, len(req)//count, rep, len(rep)//count, lat
                    assert lib.trace(args[0], min(count, 128), *args[1:])
                    before = int(stats.read_text().split()[0])
                    elapsed = lib.trace(args[0], count, *args[1:])
                    cpu = int(stats.read_text().split()[0])-before
                    assert elapsed and all(lat) and cpu > 0
                    print("read", seed, length, width, label, count*32, elapsed,
                          sorted(lat)[count*99//100], cpu, *memory(a.pid), flush=True)
                assert b("DBSIZE") == b":32768"
