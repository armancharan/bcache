"""Measure TCP replacement and immediate registered lookup in matched blocks."""

import ctypes as ct
import json
import os
import random
import socket
import sys
from time import monotonic_ns

from values import bulk, burst, exchange, frame, lib, mapped, ok, ready, register

if sys.flags.optimize:
    raise RuntimeError("requires assertions")
os.environ["SPIN"] = "0"


def trial(size, split, count):
    key = b"binary\0key"
    large = frame(b"SET", key, b"x" * size)
    head, tail = large[:split], large[split:]
    get = frame(b"GET", key)
    values = [i.to_bytes(8, "little") for i in range(count)]
    small = [frame(b"SET", key, v) for v in values]
    buf = ct.create_string_buffer(4096)
    misses = 0
    samples = []
    with mapped("pool") as (a, b):
        b.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        lib.enable(3)
        h = register(key)
        with burst(a, 1, 64):
            ready(h)
            started = monotonic_ns()
            for cmd, v in zip(small, values):
                start = monotonic_ns()
                if head:
                    b.socket.sendall(head)
                    exchange(a.normal, frame(b"PING"), b"+PONG\r\n")
                exchange(b, tail, ok)
                assert lib.registered_bytes(h, buf, len(buf)) == -1
                exchange(b, cmd, ok)
                n = lib.registered_bytes(h, buf, len(buf))
                if n < 0:
                    misses += 1
                    exchange(b, get, bulk(v))
                else:
                    assert n == 8 and buf.raw[:n] == v
                samples.append(monotonic_ns() - start)
            assert monotonic_ns() - started < 400_000_000, (
                "reduce COUNT to fit the 500ms grant"
            )
            exchange(b, get, bulk(values[-1]))
    samples.sort()
    return misses, samples[count // 2], samples[count * 99 // 100]


rng = random.Random(310)
for block in range(int(os.getenv("BLOCKS", "8"))):
    for split in (0, 32768):
        servers = os.getenv("SERVERS", "./before ./candidate").split()
        rng.shuffle(servers)
        for server in servers:
            os.environ["BIN"] = server
            count = int(os.getenv("COUNT", "256"))
            print(
                json.dumps([block, split, server, count, *trial(65000, split, count)]),
                flush=True,
            )
