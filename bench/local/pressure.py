"""Measure depth-one GETs during a burst, then verify every delayed reply.

Build client.dylib as in bench/local/README.md. From the repo root run
SERVERS="/path/to/baseline ./bcache" BLOCKS=10 python3 bench/local/pressure.py
Set CLIENTS=0 for a control without stalled readers. Set FULL=1 to fill every
slot and attempt one more connection. FULL=10 tracks memory across ten
refusal waves during continuous GETs. Set FANOUT for connections per wave. Each row is one fresh server.
"""

import concurrent.futures as cf
import json
import os
import random
import socket
import time
from threading import Event

from harness import bulk, conn, exchange, frame, ok, server, usage
from independent import Boundary, blocking, lib, word


def run(binary, clients, full):
    with server(binary) as (a, b):
        value = bytes(range(250)) * 240
        exchange(b, frame(b"SET", b"k", value), ok)
        get = frame(b"GET", b"small")
        reply = bulk(b"ready")
        exchange(b, frame(b"SET", b"small", b"ready"), ok)
        peers = [conn(b.port) for _ in range(clients)]
        for c in peers:
            c.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            exchange(c, frame(b"PING"), b"+PONG\r\n")
        # Unique sentinels make omissions and reordering visible.
        tags = [str(i).encode() for i in range(80)]
        request = b"".join(frame(b"GET", b"k") + frame(b"ECHO", tag) for tag in tags)
        expected = b"".join(bulk(value) + bulk(tag) for tag in tags)
        blocking(b)
        count = 16000
        bounds = (Boundary * count)(
            *(Boundary((j + 1) * len(get), (j + 1) * len(reply)) for j in range(count))
        )
        times = (word * (2 * count + 1))()

        def probe():
            return lib.independent_trial(
                b.socket.fileno(),
                count,
                bounds,
                get * count,
                reply * count,
                word(lib.independent_now()),
                word(0),
                False,
                times,
            )

        def drain(c):
            with c.socket.makefile("rb") as stream:
                assert stream.read(len(expected)) == expected
            exchange(c, frame(b"PING"), b"+PONG\r\n")

        if full > 1:
            before = usage(a)[1]
            for c in peers:
                c.socket.sendall(request)
            time.sleep(0.1)
            growth = [usage(a)[1] - before]
            fanout = int(os.getenv("FANOUT", "1"))
            stop = Event()

            def continuous():
                samples = []
                while not stop.is_set():
                    assert probe() == 0
                    samples.extend(times[:count])
                return sorted(samples)

            with cf.ThreadPoolExecutor(1) as pool:
                job = pool.submit(continuous)
                try:
                    time.sleep(0.01)
                    for _ in range(full):
                        waiting = [conn(b.port) for _ in range(fanout)]
                        for c in waiting:
                            with c.socket as sock, sock.makefile("rb") as stream:
                                assert stream.readline().startswith(
                                    b"-ERR max number of clients"
                                )
                        growth.append(usage(a)[1] - before)
                finally:
                    stop.set()
                samples = job.result()
            n = len(samples)
            cpu = usage(a)[0]
            time.sleep(0.5)
            idle = usage(a)[0] - cpu
            for c in peers:
                drain(c)
            return {
                "clients": clients,
                "full": full,
                "fanout": fanout,
                "gets": n,
                "mean_ns": sum(samples) / n,
                "p99_ns": samples[n * 99 // 100 - 1],
                "p999_ns": samples[n * 999 // 1000 - 1],
                "max_ns": samples[-1],
                "extra_bytes": growth,
                "idle_cpu_ns": idle,
            }

        with cf.ThreadPoolExecutor(clients + 1) as pool:
            job = pool.submit(probe)
            time.sleep(0.01)
            before = usage(a)[1]
            for c in peers:
                c.socket.sendall(request)
            if full:
                time.sleep(0.025)
                newcomer = conn(b.port)
                newcomer.socket.sendall(frame(b"PING"))
                time.sleep(0.075)
            else:
                time.sleep(0.1)
            held = usage(a)[1] - before
            start = time.monotonic_ns()
            list(pool.map(drain, peers))
            elapsed = time.monotonic_ns() - start
            assert not job.done()
            assert job.result() == 0
            if full:
                with newcomer.socket as sock, sock.makefile("rb") as stream:
                    assert stream.readline().startswith(b"-ERR max number of clients")
        samples = sorted(times[:count])
        return {
            "clients": clients,
            "full": full,
            "extra_bytes": held,
            "drain_ns": elapsed,
            "gets": count,
            "mean_ns": sum(samples) / count,
            "p99_ns": samples[count * 99 // 100 - 1],
            "p999_ns": samples[count * 999 // 1000 - 1],
            "max_ns": samples[-1],
        }


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("requires assertions")
    clients = int(os.getenv("CLIENTS", "8"))
    full = int(os.getenv("FULL", "0"))
    if full:
        os.environ["BC_CLIENTS"] = str(clients + 2)
    rng = random.Random(309)
    for k in range(int(os.getenv("BLOCKS", "5"))):
        choices = os.getenv("SERVERS", "./bcache").split()
        for name in rng.sample(choices, len(choices)):
            print(
                json.dumps(dict(block=k, name=name, **run(name, clients, full))),
                flush=True,
            )
