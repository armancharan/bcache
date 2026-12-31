"""Compare the same routed, depth-one workload on bcache and Redis."""

import array
import json
import os
import random
import resource
import statistics
import subprocess
import time
from collections import defaultdict
from pathlib import Path

from shards import exchange, route, servers, workers

if not __debug__:
    raise RuntimeError("requires assertions")


def seed(entries, clients, width, rounds):
    # Independently model all writes. Python's CRC implementation chooses
    # the owner, and an independent connection reads each final value.
    batches = [[] for _ in entries]
    for caller in range(clients):
        versions = [0] * width
        if rounds:
            rng = caller + 1
            for i in range(rounds):
                rng = (rng * 1664525 + 1013904223) & 0xFFFFFFFF
                if (i + caller) & 1:
                    versions[(rng >> 28) % width] = (caller << 16) | (i + 1)
        for k, version in enumerate(versions):
            key = b"key:%08d" % (caller * width + k)
            j = route(key, len(entries))
            if rounds:
                batches[j].append(
                    (b"GET " + key + b"\r\n", b"$8\r\n%08x\r\n" % version)
                )
            else:
                batches[j].append((b"SET " + key + b" 00000000\r\n", b"+OK\r\n"))
    for (_, _, s), batch in zip(entries, batches):
        assert batch
        for start in range(0, len(batch), 128):
            requests, replies = zip(*batch[start : start + 128])
            exchange(s, b"".join(requests), b"".join(replies))
        exchange(s, b"DBSIZE\r\n", b":%d\r\n" % len(batch))


def cpu(pid):
    return int(Path(f"/proc/{pid}/schedstat").read_text().split()[0])


def trial(name, count, clients, width, paired, rounds, observe):
    cores = sorted(os.sched_getaffinity(0))
    with workers(name, count) as entries:
        endpoints = []
        for i, (pid, port, _) in enumerate(entries):
            if paired:
                os.sched_setaffinity(pid, {cores[i]})
            endpoints.append(f"{port}:{cores[i]}")
        seed(entries, clients, width, 0)
        before = [cpu(p) for p, _, _ in entries]
        raw = subprocess.check_output(
            [
                "./owners",
                str(clients),
                str(rounds),
                str(width),
                str(int(paired)),
                *endpoints,
            ],
            timeout=40,
        )
        costs = [cpu(p) - start for (p, _, _), start in zip(entries, before)]
        rows = array.array("Q", raw)
        assert len(rows) == clients * (rounds + 2)
        elapsed = max(rows[rounds + 1 :: rounds + 2]) - min(rows[rounds :: rounds + 2])
        times = sorted(v for i, v in enumerate(rows) if i % (rounds + 2) < rounds)
        seed(entries, clients, width, rounds)
        idle = None
        if observe:
            time.sleep(0.15)
            start = sum(cpu(p) for p, _, _ in entries)
            time.sleep(1)
            idle = sum(cpu(p) for p, _, _ in entries) - start
        return [
            len(times) * 1e6 / elapsed,
            times[len(times) * 99 // 100] / 1000,
            times[len(times) * 999 // 1000] / 1000,
            sum(costs) / len(times),
            idle,
        ]


if __name__ == "__main__":
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < 4096:
        resource.setrlimit(
            resource.RLIMIT_NOFILE, (min(4096, hard) if hard != -1 else 4096, hard)
        )
    cases = [(n, w, c, False) for n in [1, 2, 4] for w in [1, 16] for c in [64, 256]]
    cases += [(4, 1, c, True) for c in [64, 256]]
    if os.getenv("SCALE") == "1":
        cases = [(n, 1, 256, True) for n in [1, 2, 4, 8, 10]]
    if len(os.sched_getaffinity(0)) < max(case[0] for case in cases):
        raise RuntimeError("need at least one logical CPU per worker")
    rng = random.Random(79)
    results = defaultdict(list)
    blocks = int(os.getenv("BLOCKS", "5"))
    requests = int(os.getenv("REQUESTS", "65536"))
    assert blocks > 0 and 0 < requests <= 64 * 4096 and requests % 512 == 0
    for b in range(blocks):
        for n, w, c, paired in rng.sample(cases, len(cases)):
            for name in rng.sample(list(servers), 2):
                data = trial(
                    name,
                    n,
                    c,
                    w,
                    paired,
                    requests // c,
                    b == 0 and w == 1 and c == 64,
                )
                results[name, n, w, c, paired].append(data)
                print(
                    "owner", json.dumps([b, name, n, w, c, paired, *data]), flush=True
                )
    assert len(results) == len(cases) * 2
    for case, v in sorted(results.items()):
        assert len(v) == blocks
        print(
            "rates",
            *case,
            *(round(statistics.median(x), 2) for x in list(zip(*v))[:4]),
            v[0][-1],
        )
