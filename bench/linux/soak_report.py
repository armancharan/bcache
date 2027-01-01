"""Check complete soak logs and report per-run measurements in processing order."""
import sys
from pathlib import Path
from statistics import median

if not __debug__:
    raise RuntimeError("assertions required")

OVERFLOW = 2**64-1
WINDOW = 4194304
MIB = 2**20


def millis(ns):
    return ">=101" if ns == OVERFLOW else f"{ns/1e6:.3f}"


def report(lines):
    tag, rate, windows, blocks, *_ = next(lines).split()
    assert tag == "schedule"
    rate, windows, blocks = map(int, (rate, windows, blocks))
    assert 1 <= windows <= 64 and 1 <= blocks <= 10 and rate > 0
    count = windows*WINDOW
    print("block server  rate   CPU%  RSS MiB   p99 ms by clock    p99.9 ms   service >=1ms")
    print("                           median   lag service total   service    count")
    for block in range(blocks):
        order = ["redis", "bcache"]
        for label in (order[::-1] if block%2 else order):
            def read():
                i, who, kind, *args = next(lines).split()
                assert (int(i), who) == (block, label)
                return kind, args

            kind, start = read()
            assert kind == "start" and len(start) == 1
            memory = []
            kind, values = read()
            while kind == "ram":
                t, rss, pss = map(float, values)
                assert rss >= pss > 0 and (not memory or t > memory[-1][0])
                memory.append((t, rss, pss))
                kind, values = read()
            samples = []
            for idx in [*range(windows), -1]:
                assert kind == "sample"
                w, n, *stats = map(int, values)
                assert w == idx and n == (WINDOW if idx >= 0 else count)
                assert len(stats) == 18 and all(x >= 0 for x in stats)
                for j in (0, 6, 12):
                    p50, p99, p999, worst, slow, over = stats[j:j+6]
                    assert p50 <= p99 <= p999 and n >= slow >= over
                    assert p999 <= worst or (p999 == OVERFLOW and over > 0)
                    assert bool(over) == (worst >= 101000000)
                    if w == -1:
                        assert worst == max(x[j+3] for x in samples)
                        assert slow == sum(x[j+4] for x in samples)
                        assert over == sum(x[j+5] for x in samples)
                assert all(stats[12+j] >= max(stats[j], stats[6+j]) for j in range(6))
                samples.append(stats)
                kind, values = read()
            assert kind == "done"
            n, elapsed, cpu, rss, pss, _ = map(int, values)
            assert n == count and cpu > 0 and rss >= pss > 0
            assert elapsed >= (n-32)*10**9//rate
            if elapsed >= 60*10**9:
                assert memory
            resident = f"{median(x[1] for x in memory)/MIB:.2f}" if memory else "n/a"
            print(block, label, round(n*1e9/elapsed), f"{100*cpu/elapsed:.2f}", resident,
                  *(millis(stats[j]) for j in (1, 7, 13, 8)), stats[10])
    assert next(lines, None) is None
    print("checked", 2*blocks*count, "timed operations")


if __name__ == "__main__":
    with Path(sys.argv[1]).open() as data:
        report(iter(data))
