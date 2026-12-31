"""Compare the release server with identical groups of serial and async writes."""

import concurrent.futures as cf
import json
import os
import random
import sys
import time
from statistics import median

from independent import (
    blocking,
    conn,
    exchange,
    frame,
    p99,
    server,
    trace,
    trial,
    usage,
)


# Experimental binary only. Digits encode the delegated group limit
# (zero leaves it uncapped), writer queues and two-digit group size.
PROFILES = {"slot16": "116", "slot32": "132", "assist32": "1132"}


def run(pool, mode, clients, block):
    os.environ["BC_WRITER"] = PROFILES.get(mode, mode)
    binary = "bcache" if mode == "base" else "bcache-writer"
    if mode in PROFILES:
        binary = "bcache-barrier"
    with server(binary) as (a, b):
        peers = [conn(b.port) for _ in range(clients)]
        for peer in peers:
            blocking(peer)
            exchange(peer, frame(b"PING"), b"+PONG\r\n")
        traces = [trace(p, i, 256, block) for i, p in enumerate(peers)]
        elapsed, cpu, client_cpu, counts, times, _ = trial(
            a, b, pool, traces, 0, False, True, block
        )
        idle = None
        if os.getenv("PAUSE", "1") != "0":
            time.sleep(0.15)
            before = usage(a)[0]
            time.sleep(1)
            idle = usage(a)[0] - before
        for peer in peers:
            peer.socket.close()
        return dict(
            mode=mode,
            clients=clients,
            block=block,
            elapsed_ns=elapsed,
            server_ns=cpu,
            client_ns=client_cpu,
            idle_ns=idle,
            **counts,
            total_ns=times,
        )


def summary():
    from collections import defaultdict

    groups = defaultdict(list)
    for line in sys.stdin:
        row = json.loads(line)
        groups[
            row["clients"],
            row["mode"],
            "paused" if row["idle_ns"] is not None else "back-to-back",
        ].append(row)
    print(
        "clients mode schedule blocks kops server_ns client_ns block99_us block999_us p99_us p999_us max_idle_ns"
    )
    for label, rows in sorted(groups.items()):
        samples = sorted(x for row in rows for x in row["total_ns"])
        print(
            *label,
            len(rows),
            round(median(len(r["total_ns"]) * 1e6 / r["elapsed_ns"] for r in rows), 1),
            *(
                round(median(r[k] / len(r["total_ns"]) for r in rows))
                for k in ("server_ns", "client_ns")
            ),
            round(median(p99(r["total_ns"]) for r in rows) / 1000),
            round(
                median(
                    sorted(r["total_ns"])[-1 - len(r["total_ns"]) // 1000] for r in rows
                )
                / 1000
            ),
            round(samples[-1 - len(samples) // 100] / 1000),
            round(samples[-1 - len(samples) // 1000] / 1000),
            max(r["idle_ns"] for r in rows)
            if all(r["idle_ns"] is not None for r in rows)
            else "-",
        )


if __name__ == "__main__":
    if sys.argv[1:] == ["--summary"]:
        summary()
        sys.exit()
    clients = int(os.getenv("CLIENTS", 256))
    blocks = int(os.getenv("BLOCKS", 10))
    if not __debug__ or clients < 32 or clients > 512 or blocks < 1:
        raise ValueError("Enable assertions and use 32–512 clients and positive blocks")
    modes = ["base", "serial", "async"]
    repeat = sys.argv[1:] == ["--repeat"]
    if repeat:
        modes = ["base", "async", "assist32"]
    elif sys.argv[1:] == ["--barrier"]:
        modes = ["base", "async", *PROFILES]
    elif sys.argv[1:]:
        raise ValueError("expected --summary, --barrier or --repeat")
    order = random.Random(4491 if repeat else 9127)
    with cf.ThreadPoolExecutor(clients) as pool:
        start = 12 if repeat else 0
        for r in range(start, start + blocks):
            for mode in order.sample(modes, len(modes)):
                print(json.dumps(run(pool, mode, clients, r)), flush=True)
