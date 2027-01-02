"""Linux appendfsync always controls. See sync_floor.md for setup."""
import bisect
import os
import random
import shutil
import statistics
import struct
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from harness import server


def pct(sorted_values, q):
    return round(sorted_values[int((len(sorted_values) - 1) * q)] / 1000, 2)


def overlap(start, end, spans, ends):
    """Count only the part of each serialized sync inside this exchange."""
    i = bisect.bisect_right(ends, start)
    total = 0
    while i < len(spans) and spans[i][0] < end:
        a, _, b = spans[i]
        total += min(end, b) - max(start, a)
        i += 1
    return total


def measure(binary, mode, clients, n):
    ram = mode in ("ram", "paced", "stall")
    trace = mode != "plain"
    root = "/dev/shm" if ram else os.environ.get("FLOOR_DISK", "/tmp")
    assert shutil.disk_usage(root).free > (n + 1) * clients * 1800 + (6 << 20)
    args = ["--appendonly", "yes", "--appendfsync", "always",
            "--auto-aof-rewrite-percentage", "0", "--no-appendfsync-on-rewrite", "no"]
    clean = dict(os.environ)
    with tempfile.TemporaryDirectory(dir=root) as folder, tempfile.TemporaryFile() as f:
        f.truncate(8 + 65536 * 24)
        env = {}
        if trace:
            env.update(LD_PRELOAD=os.path.abspath("floor.so"), FLOOR_FD=str(f.fileno()))
        if mode in ("paced", "stall"):
            env.update(FLOOR_DELAY="1")
        if mode == "stall":
            env.update(FLOOR_SPIKE="1")
        with patch.dict(os.environ, env), server(
                binary, folder=folder, extra=args, fd=f.fileno()) as (c, _):
            data = subprocess.check_output(
                ["./floor-clients", str(c.port), str(clients), str(n)], env=clean)
            assert c("DBSIZE") == (":%d" % (16 * clients)).encode()
            assert c("WAITAOF 1 0 5000") == [b":1", b":0"]
        count, = struct.unpack("Q", f.read(8))
        spans = sorted(struct.iter_unpack("QQQ", f.read(count * 24)))

    rows = list(struct.iter_unpack(f"{n+2}Q", data))
    assert len(rows) == clients
    start = min(row[-2] for row in rows)
    end = max(row[-1] for row in rows)
    spans = [s for s in spans if start <= s[0] <= end]
    lat = sorted(d for row in rows for d in row[:-2])
    result = [round(clients*n*16*1e9/(end-start)), *(pct(lat, p) for p in (.5, .99, .999))]
    if not trace:
        assert not count
        return result + ["NA"] * 9
    assert len(spans) >= n, (len(spans), n)
    assert all(a <= b <= c <= end for a, b, c in spans)
    ends = [c for a, b, c in spans]
    assert all(c <= s[0] for c, s in zip(ends, spans[1:]))
    raw = sorted(b-a for a, b, c in spans)
    duration = sorted(c-a for a, b, c in spans)
    if mode in ("paced", "stall"):
        assert duration[0] >= 250000
    if mode == "stall":
        assert sum(d >= 2250000 for d in duration) >= len(spans)//250

    residual = []
    slow = []
    threshold = lat[int((len(lat)-1)*.999)]
    for row in rows:
        t = row[-2]
        for d in row[:-2]:
            blocked = overlap(t, t+d, spans, ends)
            if d >= threshold:
                slow.append(blocked / d)
            residual.append(d - blocked)
            t += d
        assert t == row[-1]
    return result + [len(spans), round(clients*n/len(spans), 2), pct(raw, .999),
                     pct(duration, .5), pct(duration, .999), pct(duration, 1),
                     pct(sorted(residual), .999),
                     round(100 * statistics.mean(slow), 1), sum(d >= 2000000 for d in duration)]


def main():
    assert __debug__ and not any(k in os.environ for k in (
        "LD_PRELOAD", "FLOOR_DELAY", "FLOOR_SPIKE", "FLOOR_FD"))
    assert overlap(2, 15, [(1, 3, 5), (9, 12, 18)], [5, 18]) == 9
    assert overlap(5, 9, [(1, 3, 5), (9, 12, 18)], [5, 18]) == 0
    assert subprocess.check_output(["stat", "-fc", "%T", "/dev/shm"]).strip() == b"tmpfs"
    assert subprocess.check_output(["stat", "-fc", "%T", os.getenv("FLOOR_DISK", "/tmp")]).strip() not in (b"tmpfs", b"ramfs")
    builds = {"bcache": os.environ["BCACHE"], "redis": os.environ["REDIS_SERVER"]}
    n = int(os.getenv("N", "500"))
    assert 250 <= n <= 4096
    for block in range(int(os.getenv("BLOCKS", "7"))):
        for clients in map(int, os.getenv("CLIENTS", "50").split()):
            assert clients in (1, 50)
            modes = ["plain", "disk", "ram", "paced", "stall"]
            rng = random.Random(914 + block)
            rng.shuffle(modes)
            for mode in modes:
                for name in rng.sample(list(builds), 2):
                    print("floor", block, clients, n, mode, name,
                          *measure(builds[name], mode, clients, n), flush=True)


if __name__ == "__main__":
    main()
