"""One outstanding GET/SET over TCP. Measure two real servers and two controls."""
import ctypes as ct
import os
import random
import shutil
import socket
from types import SimpleNamespace

from harness import bulk, exchange, frame, key, ok
from placement import instance, place

if not __debug__:
    raise RuntimeError("assertions required")
lib = ct.CDLL("./roundtrip.so")
lib.local_cost.restype = ct.c_uint64
servers = {"redis": shutil.which("redis-server"), "bcache": os.getenv("BIN", "./bcache"),
           "replay": None, "epoll": None}
assert servers["redis"] and servers["bcache"]
allowed = os.sched_getaffinity(0)
count = int(os.getenv("POINT_COUNT", "16384"))
warm = 1024
total = warm+count
assert 1000 <= count <= 1000000


def trial(block, label, cmd, length, order):
    rng = random.Random(160000+block)
    ks = [key(i) for i in range(256)]
    initial = [rng.randbytes(length) for k in ks]
    final = initial.copy()
    seed = b"".join(frame(b"SET", k, v) for k, v in zip(ks, initial))
    indices = rng.choices(range(len(ks)), k=total)
    req, resp = [], []
    for j in indices:
        if cmd == "SET":
            final[j] = rng.randbytes(length)
            req.append(frame(b"SET", ks[j], final[j]))
            resp.append(ok)
        else:
            req.append(frame(b"GET", ks[j]))
            resp.append(bulk(initial[j]))
    width, size = len(req[0]), len(resp[0])
    requests, expected = b"".join(req), b"".join(resp)
    assert len(requests) == width*total and len(expected) == size*total
    os.sched_setaffinity(0, allowed)
    cpu = place(label)
    timer = lib.local_cost(total, expected, size, ct.create_string_buffer(expected))
    for name in order:
        peer = SimpleNamespace(replay=lib.ready_replay if name == "epoll" else lib.replay)
        with instance(servers[name], cpu, peer, total, width, expected) as (a, b, s):
            s.setblocking(True)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if a is not None:
                exchange(b, seed, ok*len(ks))
            ns = (ct.c_uint64 * total)()
            assert lib.point(s.fileno(), total, requests, width, expected, size, ns) == 0
            if a is not None:
                exchange(b, b"".join(frame(b"GET", k) for k in ks), b"".join(map(bulk, final)))
                assert b("DBSIZE") == b":256"
            samples = sorted(ns[warm:])
            assert len(samples) == count and samples[0] > 0
            print("rtt", block, label, cmd, length, name, count, sum(samples),
                  samples[count//2], samples[count*99//100], width, size,
                  round(timer/total, 2), flush=True)


for block in range(int(os.getenv("BLOCKS", "7"))):
    rng = random.Random(7314+block)
    shapes = [(label, cmd, length) for label in ("default", "separate", "same")
              for cmd in ("GET", "SET") for length in (8, 128)]
    for shape in rng.sample(shapes, len(shapes)):
        trial(block, *shape, rng.sample(list(servers), len(servers)))
