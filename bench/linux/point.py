"""Same 256-key trace and dataset as the warm registered-key experiment."""

import ctypes as ct
import json
import os
import random
import shutil
import socket
import statistics as st
from collections import defaultdict

from harness import bulk, exchange, frame, key, load, ok, server, val

if not __debug__:
    raise RuntimeError("requires assertions")
lib = ct.CDLL("./point.so")
count = 65536
rng = random.Random(412)
rows = defaultdict(list)
binaries = {"bcache": os.environ["BIN"], "redis": shutil.which("redis-server")}
for block in range(int(os.getenv("BLOCKS", "6"))):
    indices = random.Random(600 + block % 2).choices(range(256), k=count)
    names = [key(i) for i in indices]
    for command in rng.sample(["GET", "SET"], 2):
        write = command == "SET"
        values = [val(100000 + j if write else i) for j, i in enumerate(indices)]
        requests = b"".join(
            frame(b"SET", k, v) if write else frame(b"GET", k)
            for k, v in zip(names, values)
        )
        expected = ok * count if write else b"".join(map(bulk, values))
        final = dict(zip(names, values))
        for mode in rng.sample(list(binaries), 2):
            with server(binaries[mode]) as (a, b):
                s = a.socket
                s.setblocking(True)
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                load(s)
                for i in range(256):
                    exchange(a, frame(b"GET", key(i)), bulk(val(i)))
                ns = (ct.c_uint64 * count)()
                assert (
                    lib.point(
                        s.fileno(),
                        count,
                        requests,
                        len(requests) // count,
                        expected,
                        len(expected) // count,
                        ns,
                    )
                    == 0
                )
                b.socket.setblocking(True)
                exchange(
                    b,
                    b"".join(frame(b"GET", k) for k in final),
                    b"".join(map(bulk, final.values())),
                )
                times = sorted(ns)
                data = [
                    sum(times) / count,
                    times[count // 2],
                    times[count * 99 // 100],
                    times[count * 999 // 1000],
                ]
                rows[mode, command].append(data)
                print("point", json.dumps([block, mode, command, *data]), flush=True)
for key_, data in sorted(rows.items()):
    print(
        "TCP ns mean/p50/p99/p999", *key_, *(round(st.median(x), 2) for x in zip(*data))
    )
