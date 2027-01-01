"""One outstanding TCP command. Verify every response in the native driver."""

import ctypes as ct
import json
import os
import random
import shutil
import socket
import statistics as st
from collections import defaultdict
from pathlib import Path

from harness import bulk, exchange, frame, key, ok, server, val

if not __debug__:
    raise RuntimeError("requires assertions")
lib = ct.CDLL("./point.so")
size = int(os.getenv("KEYSPACE", "262144"))
assert size >= 1024 and size % 256 == 0
servers = {
    "base": "./base",
    "candidate": "./bcache",
    "redis": shutil.which("redis-server"),
}
order = random.Random(721)
rows = defaultdict(list)


def cpu(pid):
    return int(Path(f"/proc/{pid}/schedstat").read_text().split()[0])


def verify(a):
    # Every batch width, scalar tails, holes, duplicates and non-strings.
    wrong = key(size + 1)
    exchange(a, frame(b"LPUSH", wrong, b"x"), b":1\r\n")
    for n in (31, 32, 33, 63, 64, 65, 1025):
        ids = [i % 47 if i % 9 else size + i % 2 for i in range(n)]
        names = [key(i) for i in ids]
        replies = [bulk(val(i)) if i < size else b"$-1\r\n" for i in ids]
        if n == 65:
            names[36] = b"binary\x00"
            replies[36] = b"$-1\r\n"
        exchange(a, frame(b"MGET", *names), b"*%d\r\n" % n + b"".join(replies))
    exchange(a, frame(b"DEL", wrong), b":1\r\n")


def trace(width, domain, seed):
    rng = random.Random(seed)
    count = max(512, 131072 // width)
    names, replies = [], []
    for _ in range(count):
        ids = rng.choices(range(domain), k=width)
        names.append(frame(b"MGET", *(key(i) for i in ids)))
        replies.append(b"*%d\r\n" % width + b"".join(bulk(val(i)) for i in ids))
    return count, b"".join(names), b"".join(replies)


blocks = int(os.getenv("BLOCKS", "5"))
cases = [(32, size), (256, size), (1024, size), (256, 256)]
for block in range(blocks):
    traces = {case: trace(*case, block + 370) for case in cases}
    for mode in order.sample(list(servers), len(servers)):
        with server(servers[mode]) as (a, b):
            s = a.socket
            s.setblocking(True)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            for start in range(0, size, 256):
                exchange(
                    a,
                    b"".join(
                        frame(b"SET", key(i), val(i)) for i in range(start, start + 256)
                    ),
                    ok * 256,
                )
            verify(a)
            for case in order.sample(cases, len(cases)):
                width, domain = case
                count, req, rep = traces[case]
                ns = (ct.c_uint64 * count)()
                for i in range(32):
                    exchange(
                        a,
                        req[i * (len(req) // count) : (i + 1) * (len(req) // count)],
                        rep[i * (len(rep) // count) : (i + 1) * (len(rep) // count)],
                    )
                start = cpu(a.pid)
                assert (
                    lib.point(
                        s.fileno(),
                        count,
                        req,
                        len(req) // count,
                        rep,
                        len(rep) // count,
                        ns,
                    )
                    == 0
                )
                used = cpu(a.pid) - start
                data = [
                    sum(ns) / count,
                    sorted(ns)[count * 99 // 100],
                    used / (count * width),
                ]
                rows[mode, width, domain].append(data)
                print(
                    "multi",
                    json.dumps([block, mode, width, domain, count, *data]),
                    flush=True,
                )
assert len(rows) == len(cases) * len(servers)
for k, v in sorted(rows.items()):
    assert len(v) == blocks
    print(
        "MGET mean_ns p99_ns cpu_ns/key", *k, *(round(st.median(x), 2) for x in zip(*v))
    )
