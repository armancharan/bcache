"""Check matched Django session trials and report medians across fresh processes."""
from collections import defaultdict
from pathlib import Path
from random import Random
from statistics import median
import sys

if not __debug__:
    raise RuntimeError("assertions required")


def parse(text):
    rows = iter(text.splitlines())
    assert next(rows) == "Django 5.2.20 redis-py 6.4.0"
    client, a, server, b = next(rows).split()
    assert (client, server) == ("client", "server") and a != b
    samples = defaultdict(list)
    for seed in range(9121, 9125):
        order = ["redis-server", "bcache"]
        if seed % 2 == 0:
            order.reverse()
        for size in Random(seed).sample([1, 8, 96], 3):
            for name in order:
                assert next(rows).startswith(f"ready {name} ")
                sample = []
                counts = []
                for op in ("read", "edit"):
                    prefix = f"cart {name} {seed} {size} 64 "
                    row = next(rows)
                    assert row.startswith(prefix)
                    width, before, after, kind, count, p50, p99 = row[len(prefix):].split()
                    assert kind == op and 0 < int(p50) <= int(p99)
                    assert min(int(before), int(after), int(count)) > 0
                    assert int(width) == {1: 68, 8: 209, 96: 1969}[size]
                    memory = [int(before) / 1024, int(after) / 1024]
                    if op == "read":
                        sample.extend(memory)
                    assert sample[:2] == memory
                    counts.append(int(count))
                    sample.extend([int(p50) / 1000, int(p99) / 1000])
                assert sum(counts) == 32768
                if name == order[0]:
                    reference = counts
                assert counts == reference
                samples[size, name].append(sample)
    assert next(rows, None) is None
    return samples


if __name__ == "__main__":
    log = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("carts.txt")
    samples = parse(log.read_text())
    print("lines server RSS_MiB_loaded after read_us_p50 p99 edit_us_p50 p99")
    for key, trials in sorted(samples.items()):
        print(*key, *(round(median(col), 2) for col in zip(*trials)))
    print("lines bcache lower in pairs out of four, same column order")
    for size in (1, 8, 96):
        pairs = zip(samples[size, "bcache"], samples[size, "redis-server"])
        wins = [[a < b for a, b in zip(x, y)] for x, y in pairs]
        print(size, *map(sum, zip(*wins)))
