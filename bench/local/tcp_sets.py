"""Measure readiness to individual TCP acknowledgement for bursts of plain SET."""

import math
import struct
import contextlib
import ctypes as ct
import json
import os
import random
import socket
import statistics as st
import sys
import time

from harness import bulk, exchange, frame, key, lib, load, server, val

modes = ["serial", "sockets", "pipeline", "gather", "packed"]


def cpu(pid):
    data = (ct.c_uint64 * 3)()
    assert lib.usage(pid, data) == 0
    return data[0]


def check_error():
    # A wrong-arity SET between two valid writes of equal frame width.
    with server(os.getenv("BIN", "bcache")) as (a, b):
        a.socket.setblocking(True)
        a.socket.setsockopt(
            socket.SOL_SOCKET, socket.SO_RCVTIMEO, struct.pack("ll", 2, 0)
        )
        fds = (ct.c_int * 1)(a.socket.fileno())
        times = (ct.c_uint64 * 3)()
        first = frame(b"SET", b"abc", b"123")
        bad = frame(b"SET", b"missing-val")
        last = frame(b"SET", b"abc", b"456")
        assert len(first) == len(bad) == len(last)
        assert (
            lib.tcp_sets(
                fds, 3, 1, modes.index("gather"), first + bad + last, len(first), times
            )
            == -1
        )
        assert times[0] and not times[1] and not times[2]
        for _ in range(100):
            if b("GET abc") == b"456":
                return
            time.sleep(0.001)
        raise AssertionError("expected the final SET to take effect")


def trial(n, block, mode, ids):
    with server(os.getenv("BIN", "bcache")) as (a, b), contextlib.ExitStack() as stack:
        load(b.socket)
        sockets = [a.socket]
        if mode == "sockets":
            for _ in range(n - 1):
                sockets.append(
                    stack.enter_context(
                        socket.create_connection(("127.0.0.1", a.port), timeout=2)
                    )
                )
        for s in sockets:
            s.setblocking(True)
            for opt in (socket.SO_RCVTIMEO, socket.SO_SNDTIMEO):
                s.setsockopt(socket.SOL_SOCKET, opt, struct.pack("ll", 2, 0))
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.sendall(b"PING\r\n")
            assert s.recv(7, socket.MSG_WAITALL) == b"+PONG\r\n"
        fds = (ct.c_int * len(sockets))(*(s.fileno() for s in sockets))
        data = b"".join(
            frame(b"SET", key(i), val(j + 100000)) for j, i in enumerate(ids)
        )
        times = (ct.c_uint64 * len(ids))()
        client = cpu(os.getpid())
        before = cpu(a.pid)
        start = time.monotonic_ns()
        result = lib.tcp_sets(
            fds, n, len(ids) // n, modes.index(mode), data, len(data) // len(ids), times
        )
        elapsed = time.monotonic_ns() - start
        service = cpu(a.pid) - before
        cost = cpu(os.getpid()) - client
        if result:
            raise RuntimeError((n, block, mode))
        last = {i: val(j + 100000) for j, i in enumerate(ids)}
        exchange(
            b,
            b"".join(frame(b"GET", key(i)) for i in last),
            b"".join(bulk(v) for v in last.values()),
        )
        print(
            json.dumps([n, block, mode, elapsed, service, cost, list(times)]),
            flush=True,
        )


def report():
    groups = {}
    for line in sys.stdin:
        n, block, mode, elapsed, service, cost, times = json.loads(line)
        lat, cpu_s, cpu_c, rate = groups.setdefault((n, mode), ([], [], [], []))
        lat.extend(times)
        cpu_s.append(service / len(times))
        cpu_c.append(cost / len(times))
        rate.append(len(times) * 1e9 / elapsed)
    print("ready method p50_us p99_us server_ns/op client_ns/op SET/s")
    for (n, mode), (lat, cpu_s, cpu_c, rate) in sorted(groups.items()):
        lat.sort()
        print(
            n,
            mode,
            *(round(lat[math.ceil(len(lat) * p) - 1] / 1000, 3) for p in (0.5, 0.99)),
            *(round(st.median(v)) for v in (cpu_s, cpu_c, rate)),
        )


if __name__ == "__main__":
    if sys.flags.optimize:
        raise RuntimeError("checks require assertions")
    if sys.argv[1:] == ["report"]:
        report()
    else:
        check_error()
        rng = random.Random(int(os.getenv("SEED", 25)))
        for block in range(int(os.getenv("BLOCKS", 8))):
            for n, rounds in [(1, 1024), (4, 384), (16, 128), (64, 64)]:
                ids = [i for _ in range(rounds) for i in rng.sample(range(256), n)]
                for mode in rng.sample(modes, len(modes)):
                    trial(n, block, mode, ids)
