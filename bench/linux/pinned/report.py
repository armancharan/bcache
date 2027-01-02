"""Audit the four pinned Linux measurement jobs and print paired medians."""
from collections import defaultdict
from pathlib import Path
from statistics import median
import sys

DIGEST = "3569f63807c08d232eb21c23898c77c59fa0477dc960f230ad34b179f232c9f8"
SERVERS = ("bcache", "redis")
MIB = 2**20

if not __debug__:
    raise RuntimeError("run with assertions enabled")


def lines(path, tag):
    for line in path.read_text().splitlines():
        row = line.split()
        if row and row[0] == tag:
            yield row[1:]


def paired(path, shapes, first):
    samples = defaultdict(dict)
    steady = path.name == "steady"
    tag = {"sessions": "sessions", "flows": "flow", "steady": "paced"}[path.name]
    for row in lines(path, tag):
        block, shape, depth, server, *values = row
        n, duration, p50, p99, cpu, rss, pss, *more = map(int, values)
        assert duration > p99 >= p50 > 0 and rss >= pss > 0 and cpu > 0
        if steady:
            assert shape == "32" and n == 2097152
            rate, lag, total50, total99, total999 = more
            assert total999 >= total99 >= max(p99, total50, lag)
            assert duration >= (n - 32) * 10**9 // rate
            shape, p99 = str(rate), total99
        else:
            assert n == 262144 and len(more) == int(tag == "sessions")
        key = shape, int(depth), server
        index = int(block)
        assert index not in samples[key], (path, key, index)
        samples[key][index] = (n * 1e9 / duration, p99 / 1000, rss / MIB, cpu / n)
        if steady:
            samples[key][index] += (total999 / 1000,)

    depths = [1] if steady else [1, 16]
    assert set(samples) == {(s, d, b) for s in shapes for d in depths for b in SERVERS}
    print(path.parent.name, path.name, "ops/s p99_us rss_MiB cpu_ns/op",
          "scheduled_p999_us" if steady else "", "| bcache then Redis | paired wins")
    for shape in shapes:
        for depth in depths:
            a, b = [samples[shape, depth, server] for server in SERVERS]
            assert a.keys() == b.keys() == set(range(first, first + 7))
            wins = [sum(a[i][j] > b[i][j] if j == 0 else a[i][j] < b[i][j] for i in a)
                    for j in range(len(a[first]))]
            x, y = [[round(median(col), 2) for col in zip(*d.values())] for d in (a, b)]
            print(shape, depth, *x, "|", *y, "|", *wins)


def capped(path, cases, first):
    samples = defaultdict(dict)
    for tag in ("oom", "paced"):
        for server, limit, size, seed, *values in lines(path, tag):
            if tag == "oom":
                label, rate = values
                assert label == "paced"
                result = None
            else:
                rate, peak, duration, p50, p99, cpu, service, lag = map(int, values)
                assert duration > p99 >= max(p50, service, lag) and cpu > 0
                assert 0 < min(p50, service) and 0 <= lag
                assert 0 < peak
                result = round(peak / MIB, 2), round(p99 / 1000, 2)
            key = int(limit), int(size), int(rate), server
            assert int(seed) not in samples[key]
            samples[key][int(seed)] = result
    expected = {(*c, b) for c in cases for b in ("bcache", "redis-server")}
    assert set(samples) == expected
    print(path.parent.name, path.name, "MiB population rate server | (peak MiB, scheduled p99 us) by seed")
    for key in sorted(samples):
        assert set(samples[key]) == {first, first + 1}
        print(*key, *(samples[key][i] or "OOM" for i in (first, first + 1)))


def report(root, digest=DIGEST):
    for job in ("tcp", "capacity", "repeat", "steady"):
        assert (root / job / "binary").read_text().split() == [digest, "bcache"], job
    for job, offset in (("tcp", 0), ("repeat", 200)):
        paired(root / job / "flows", ("session", "profile", "listing", "limiter"), 3301 + offset)
        paired(root / job / "sessions", ("65536", "1048576"), 4201 + offset)
    paired(root / "steady" / "steady", ("60000", "80000"), 0)
    for job in ("capacity", "repeat"):
        capped(root / job / "refill", [(n, 1000064, 48000) for n in (224, 256, 320)], 8321)
    capped(root / "capacity" / "paced", [(256, 917504, r) for r in (32000, 64000, 96000)], 8121)


if __name__ == "__main__":
    report(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent)
