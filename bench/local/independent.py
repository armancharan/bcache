"""Depth-one TCP latency from scheduled release through validated reply."""

import concurrent.futures as cf
import ctypes as ct
import json
import os
import random
import sys
import time
from threading import Barrier

from window import (
    Boundary,
    blocking,
    bulk,
    conn,
    exchange,
    frame,
    key,
    lib,
    ok,
    server,
    usage,
    word,
)

lib.independent_now.restype = word


COUNTERS = ("unix_calls", "mach_calls", "switches")


def activity(pid):
    data = (ct.c_uint32 * len(COUNTERS))()
    if lib.server_activity(pid, data):
        raise RuntimeError("cannot sample server task counters")
    return dict(zip(COUNTERS, data))


def trace(peer, index, count, seed):
    rng = random.Random((seed << 32) + index)
    name = key(index)
    value = initial = rng.randbytes(8)
    commands, expected = bytearray(), bytearray()
    bounds = (Boundary * count)()
    for j in range(count):
        if (index + j) % 2:
            value = rng.randbytes(8)
            commands.extend(frame(b"SET", name, value))
            expected.extend(ok)
        else:
            commands.extend(frame(b"GET", name))
            expected.extend(bulk(value))
        bounds[j] = Boundary(len(commands), len(expected))
    args = (peer.socket.fileno(), count, bounds, bytes(commands), bytes(expected))
    return name, initial, value, args


def trial(a, b, pool, traces, hz, spread, precise, seed):
    count = traces[0][-1][1]
    period = round(1e9 / hz) if hz else 0
    rng = random.Random(seed)
    start = 0

    def release():
        nonlocal start
        start = lib.independent_now() + 30_000_000

    gate = Barrier(len(traces), action=release, timeout=5)

    def task(args, phase):
        times = (word * (2 * args[1] + 1))()
        gate.wait()
        status = lib.independent_trial(
            *args, word(start + phase), word(period), precise, times
        )
        if status:
            raise RuntimeError(status)
        return times

    for name, initial, _, _ in traces:
        exchange(b, frame(b"SET", name, initial), ok)
    first = activity(a.pid)
    before = usage(a)[0]
    client_start = time.process_time_ns()
    jobs = [
        pool.submit(task, args, rng.randrange(period) if spread else 0)
        for _, _, _, args in traces
    ]
    results = [job.result() for job in jobs]
    client_cpu = time.process_time_ns() - client_start
    cpu = usage(a)[0] - before
    last = activity(a.pid)
    delta = {k: (last[k] - first[k]) % (1 << 32) for k in COUNTERS}
    elapsed = max(t[-1] for t in results) - start
    for name, _, final, _ in traces:
        exchange(b, frame(b"GET", name), bulk(final))
    return (
        max(elapsed, count * period),
        cpu,
        client_cpu,
        delta,
        [x for t in results for x in t[:count]],
        [x for t in results for x in t[count:-1]],
    )


def p99(samples):
    return sorted(samples)[-1 - len(samples) // 100]


def summarize(lines):
    from collections import defaultdict
    from statistics import median

    groups = defaultdict(list)
    for line in lines:
        row = json.loads(line)
        groups[row["clients"], row["hz"], row["timer"], row["phase"]].append(row)
    print(
        "clients Hz timer phase blocks kops server_ns client_ns median_p99_us pooled_p99_us dispatch_p99_us",
        *(k + "/op" for k in COUNTERS),
    )
    for label, rows in sorted(groups.items()):
        samples = [v for r in rows for v in r["total_ns"]]
        late = [v for r in rows for v in r["dispatch_ns"]]
        print(
            *label,
            len(rows),
            round(median(len(r["total_ns"]) * 1e6 / r["elapsed_ns"] for r in rows), 1),
            *(
                round(median(r[k] / len(r["total_ns"]) for r in rows))
                for k in ("server_cpu_ns", "client_cpu_ns")
            ),
            round(median(p99(r["total_ns"]) for r in rows) / 1000),
            round(p99(samples) / 1000),
            round(p99(late) / 1000),
            *(
                round(median(r[k] / len(r["total_ns"]) for r in rows), 5)
                if all(k in r for r in rows)
                else "-"
                for k in COUNTERS
            ),
        )


if __name__ == "__main__":
    if sys.argv[1:] == ["--summary"]:
        summarize(sys.stdin)
        sys.exit(0)
    clients = int(os.getenv("CLIENTS", 256))
    count = int(os.getenv("ROUNDS", 128))
    rates = [int(x) for x in os.getenv("RATES", "100 250 400 500").split()]
    blocks = int(os.getenv("BLOCKS", 5))
    if (
        not __debug__
        or min(count, clients, blocks) < 1
        or any(hz < 1 or hz > 1_000_000_000 for hz in rates)
    ):
        raise ValueError("Use positive counts and rates with Python assertions enabled")
    cases = [(0, False, True)] + [(hz, s, True) for hz in rates for s in (False, True)]
    if os.getenv("COMPARE_TIMERS") == "1":
        cases.extend((hz, s, False) for hz in rates for s in (False, True))
    order = random.Random(102)
    with server() as (a, b), cf.ThreadPoolExecutor(clients) as pool:
        peers = [conn(b.port) for _ in range(clients)]
        for peer in peers:
            blocking(peer)
            exchange(peer, frame(b"PING"), b"+PONG\r\n")
        for r in range(blocks):
            traces = [trace(p, i, count, r) for i, p in enumerate(peers)]
            for hz, spread, precise in order.sample(cases, len(cases)):
                elapsed, cpu, client_cpu, delta, times, late = trial(
                    a, b, pool, traces, hz, spread, precise, r
                )
                print(
                    json.dumps(
                        dict(
                            block=r,
                            clients=clients,
                            hz=hz,
                            phase="random" if spread else "aligned" if hz else "closed",
                            timer="critical" if precise else "mach",
                            elapsed_ns=elapsed,
                            server_cpu_ns=cpu,
                            client_cpu_ns=client_cpu,
                            **delta,
                            total_ns=times,
                            dispatch_ns=late,
                        )
                    ),
                    flush=True,
                )
