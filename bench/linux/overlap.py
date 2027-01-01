"""Linux TCP SETs. A single connection with bounded outstanding batches."""
import ctypes as ct
import os
import random
import re
import shutil
import socket
import struct
from pathlib import Path

from harness import bulk, exchange, frame, key, ok, server, val

if not __debug__:
    raise RuntimeError("assertions required")
lib = ct.CDLL("./overlap.so")
lib.window.restype = ct.c_uint64
size = 262144
ops = int(os.getenv("OPS", "262144"))
assert ops >= 65536 and ops % 1024 == 0
modes = {"base": "./base", "early": "./bcache", "redis": shutil.which("redis-server")}
cpus = sorted(os.sched_getaffinity(0))


def siblings(i):
    return Path(f"/sys/devices/system/cpu/cpu{i}/topology/thread_siblings_list").read_text()


client = cpus[0]
peer = next(i for i in cpus if siblings(i) != siblings(client))
print("placement", client, peer, flush=True)
os.sched_setaffinity(0, {client})
headers = [frame(b"SET", key(i), b"00000000")[:-10] for i in range(size)]
gets = [frame(b"GET", key(i)) for i in range(size)]
seed = b"".join(h + val(i) + b"\r\n" for i, h in enumerate(headers))
stride = len(seed)//size
cases = [(32, 1, False), (32, 4, False), (256, 1, False), (256, 4, False),
         (1024, 1, False), (1024, 2, False), (1024, 4, False), (1024, 1, True)]


trial = os.getenv("SET_CPU")
if trial:
    assert trial in ("compare", "profile", "locality")
    modes = {"base": "./base", "ahead": "./ahead", "spans": "./bcache", "redis": modes["redis"]}
    if trial == "locality":
        modes = {"base": "./base", "slots": "./slots", "keys": "./keys", "both": "./bcache", "redis": modes["redis"]}
    if trial == "profile":
        modes = {"profile": "./profile"}
    cases = [(256, 4, False), (1024, 1, False), (1024, 4, False)]
cases = [(*case, size) for case in cases]
if trial:
    cases.append((1024, 4, False, 256))


def counters(conn):
    stats = conn("INFO stats")
    return [int(re.search(rb"cost_%d:(\d+)" % i, stats)[1]) for i in range(7)]


def cpu(pid):
    return int(Path(f"/proc/{pid}/schedstat").read_text().split()[0])


def run(a, data, w, depth, probe):
    count = len(data)//(w*stride)
    assert len(data) == count*w*stride
    lat = (ct.c_uint64 * count)()
    first = (ct.c_uint64 * count)() if probe else None
    expected = ok*w
    before = cpu(a.pid)
    elapsed = lib.window(a.socket.fileno(), count, data, w*stride, expected,
                         len(expected), depth, lat, first)
    used = cpu(a.pid)-before
    assert elapsed and all(lat), (w, depth, probe)
    return (count, elapsed, sum(lat)/count, sorted(lat)[count*99//100],
            used/(count*w), sum(first)/count if first else 0)


def traces(block):
    rng = random.Random(2500 + block)
    uniform = rng.choices(range(size), k=ops)
    for j, case in enumerate(rng.sample(cases, len(cases))):
        ids = uniform if case[3] == size else [i % case[3] for i in uniform]
        changed = sorted(set(ids))
        # Same keys across depths, distinct value for every write in a block.
        values = [struct.pack("<II", j, i) for i in range(ops)]
        data = b"".join(headers[k] + v + b"\r\n" for k, v in zip(ids, values))
        final = dict(zip(ids, values))
        checks = []
        for off in range(0, len(changed), 512):
            group = changed[off:off+512]
            checks.append((b"".join(gets[i] for i in group), b"".join(bulk(final[i]) for i in group)))
        yield case, data, checks


for block in range(int(os.getenv("BLOCKS", "9"))):
    batches = list(traces(block))
    for mode in random.Random(620+block).sample(list(modes), len(modes)):
        with server(modes[mode]) as (a, b):
            os.sched_setaffinity(a.pid, {peer})
            assert os.sched_getaffinity(a.pid) == {peer}
            a.socket.setblocking(True)
            a.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            for opt in (socket.SO_RCVTIMEO, socket.SO_SNDTIMEO):
                a.socket.setsockopt(socket.SOL_SOCKET, opt, struct.pack("ll", 5, 0))
            for off in range(0, len(seed), 512*stride):
                exchange(a, seed[off:off+512*stride], ok*512)
            for (width, depth, probe, domain), data, checks in batches:
                run(a, seed[:16*width*stride], width, depth, probe)
                if mode == "profile":
                    before = counters(a)
                results = run(a, data, width, depth, probe)
                for payload, result in checks:
                    exchange(b, payload, result)
                if mode == "profile":
                    delta = [y-x for x, y in zip(before, counters(a))]
                    assert 0 < delta[5] <= ops
                    print("profile", block, width, depth, domain, *delta, flush=True)
                elif trial:
                    print("cpu", block, mode, width, depth, domain, *results, flush=True)
                else:
                    print("overlap", block, mode, width, depth, int(probe), *results, flush=True)
    del batches
