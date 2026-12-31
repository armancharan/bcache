"""Measure depth-one GETs during a burst, then verify every delayed reply.

Build client.dylib as in bench/local/README.md. From the repo root run
SERVERS="/path/to/baseline ./bcache" BLOCKS=10 python3 bench/local/pressure.py
Set CLIENTS=0 for a control without stalled readers. Set FULL=1 to fill every
slot and attempt one more connection. FULL=10 tracks memory across ten
refusal waves during continuous GETs. Set FANOUT for connections per wave.
For FULL > 1, PHASES=1 leaves 60 ms between waves and reports GETs completing
0–50, 50–380 and 380–450 ms after each wave starts. These are time windows,
not a classification of what caused a particular stall. SPREAD_MS paces
connection attempts within each wave. ISOLATE=1 moves only the GET probe
to a second server on the same host. Each row uses fresh servers.
"""

import concurrent.futures as cf
import json
import os
import random
import socket
import time
from bisect import bisect_right
from contextlib import ExitStack
from threading import Event

from harness import bulk, conn, exchange, frame, ok, server, usage
from independent import Boundary, blocking, lib, word


def phase_stats(starts, blocks):
    # At depth one the native trial uses the previous completion as the
    # next release. Walk backwards from the last completion in each block.
    buckets = {"arrival": [], "expiry": [], "between": []}
    for end, block in blocks:
        for ns in reversed(block):
            wave = bisect_right(starts, end) - 1
            if wave < 0:
                break
            age = end - starts[wave]
            if age < 50_000_000:
                buckets["arrival"].append(ns)
            elif age < 380_000_000:
                buckets["between"].append(ns)
            elif age < 450_000_000:
                buckets["expiry"].append(ns)
            end -= ns
    windows = {}
    for phase, values in buckets.items():
        values.sort()
        n = len(values)
        if not n:
            raise RuntimeError(f"no GETs observed during {phase}")
        windows[phase] = {
            "gets": n,
            "p99_ns": values[(n * 99 - 1) // 100],
            "p999_ns": values[(n * 999 - 1) // 1000],
            "max_ns": values[-1],
        }
    return windows


def run(binary, clients, full):
    with ExitStack() as stack:
        a, b = stack.enter_context(server(binary))
        isolated = full > 1 and os.getenv("ISOLATE") == "1"
        healthy = stack.enter_context(server(binary))[1] if isolated else b
        value = bytes(range(250)) * 240
        exchange(b, frame(b"SET", b"k", value), ok)
        get = frame(b"GET", b"small")
        reply = bulk(b"ready")
        exchange(healthy, frame(b"SET", b"small", b"ready"), ok)
        peers = [conn(b.port) for _ in range(clients)]
        for c in peers:
            c.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            exchange(c, frame(b"PING"), b"+PONG\r\n")
        # Unique sentinels make omissions and reordering visible.
        tags = [str(i).encode() for i in range(80)]
        request = b"".join(frame(b"GET", b"k") + frame(b"ECHO", tag) for tag in tags)
        expected = b"".join(bulk(value) + bulk(tag) for tag in tags)
        blocking(healthy)
        count = 16000
        bounds = (Boundary * count)(
            *(Boundary((j + 1) * len(get), (j + 1) * len(reply)) for j in range(count))
        )
        times = (word * (2 * count + 1))()

        def probe():
            return lib.independent_trial(
                healthy.socket.fileno(),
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
            spread = int(os.getenv("SPREAD_MS", "0"))
            if fanout < 1 or spread < 0:
                raise ValueError("FANOUT must be positive and SPREAD_MS nonnegative")
            stop = Event()
            starts = []
            blocks = []
            phases = os.getenv("PHASES") == "1"

            def continuous():
                samples = []
                while not stop.is_set():
                    assert probe() == 0
                    block = times[:count]
                    if phases:
                        blocks.append((times[2 * count], block))
                    samples.extend(block)
                return sorted(samples)

            with cf.ThreadPoolExecutor(1) as pool:
                job = pool.submit(continuous)
                try:
                    time.sleep(0.01)
                    for _ in range(full):
                        if phases:
                            time.sleep(0.06)
                            starts.append(lib.independent_now())
                        waiting = []
                        started = time.monotonic_ns()
                        for j in range(fanout):
                            if spread:
                                due = started + j * spread * 1000000 // fanout
                                remaining = due - time.monotonic_ns()
                                if remaining > 0:
                                    time.sleep(remaining / 1e9)
                            waiting.append(conn(b.port))
                        for c in waiting:
                            with c.socket as sock, sock.makefile("rb") as stream:
                                assert stream.readline().startswith(
                                    b"-ERR max number of clients"
                                )
                        growth.append(usage(a)[1] - before)
                finally:
                    stop.set()
                samples = job.result()
            windows = {}
            if phases:
                windows = phase_stats(starts, blocks)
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
                "spread_ms": spread,
                "isolated": isolated,
                **windows,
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
