"""Adversarial checks for the ordered-worker benchmark's limited contract."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import ctypes as ct
import select
import socket
import threading

from ordered import clients, frame, keys, measure, owner
from shards import exchange, route, workers


def switch_test(failure):
    with ExitStack() as stack:
        fds = (ct.c_int * (2*clients))()
        peers = []
        for j in range(2):
            a, b = socket.socketpair()
            stack.enter_context(a)
            stack.enter_context(b)
            b.settimeout(5)
            fds[j*clients] = a.fileno()
            peers.append(b)
        # One logical client with two outstanding commands in each batch.
        lat = (ct.c_uint64 * 2)()
        mid = (ct.c_uint * clients)()
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(measure, fds, b"A"*clients+b"B"*clients, 1, 2,
                              2, lat, mid, 0, 1, 2, 1)
            a, b = peers
            assert a.recv(1) == b"A"
            a.sendall(b"+OK\r\n+OK\r")
            assert not select.select([b], [], [], 0.05)[0]
            if failure:
                if failure == "eof":
                    a.shutdown(socket.SHUT_WR)
                else:
                    a.sendall(b"X")
                assert job.result(timeout=6) == 0
                assert not select.select([b], [], [], 0)[0]
            else:
                a.sendall(b"\n")
                assert b.recv(1) == b"B"
                b.sendall(b"+OK\r\n"*2)
                assert job.result(timeout=6) and all(lat)


def update(entries, a, b, v, transaction):
    sock = entries[owner((a, b), len(entries))][2]
    if transaction:
        wire = frame(b"MULTI")+frame(b"SET", a, v)+frame(b"SET", b, v)+frame(b"EXEC")
        exchange(sock, wire, b"+OK\r\n+QUEUED\r\n+QUEUED\r\n*2\r\n+OK\r\n+OK\r\n")
    else:
        exchange(sock, frame(b"MSET", a, v, b, v), b"+OK\r\n")


def check(name):
    with workers(name, 2) as entries:
        a, b = [k for k in keys[:64] if route(k, 2) == 0][:2]
        c = next(k for k in keys if route(k, 2) == 1)
        update(entries, a, b, b"0", False)
        exchange(entries[1][2], frame(b"SET", c, b"0"), b"+OK\r\n")
        for tx in [False, True]:
            try:
                update(entries, a, c, b"1", tx)
            except ValueError:
                pass
            else:
                raise AssertionError("split update accepted")
            for i, k in enumerate((a, c)):
                exchange(entries[i][2], frame(b"GET", k), b"$1\r\n0\r\n")

        barrier = threading.Barrier(2, timeout=5)

        def observe():
            with socket.create_connection(("127.0.0.1", entries[0][1]), 5) as s:
                with s.makefile("rb") as f:
                    barrier.wait()
                    for _ in range(512):
                        s.sendall(frame(b"MGET", a, b))
                        assert f.readline() == b"*2\r\n"
                        assert f.readline() == b"$1\r\n"
                        v = f.readline()
                        assert v in (b"0\r\n", b"1\r\n")
                        assert f.readline() == b"$1\r\n" and f.readline() == v

        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(observe)
            barrier.wait()
            for j in range(512):
                update(entries, a, b, str(j % 2).encode(), bool((j//2) % 2))
            job.result()
        exchange(entries[0][2], frame(b"MGET", a, b), b"*2\r\n$1\r\n1\r\n$1\r\n1\r\n")
        print("ordered checks passed", name, flush=True)


for fault in (None, "bad", "eof"):
    switch_test(fault)
for binary in ("bcache", "redis"):
    check(binary)
