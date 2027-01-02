"""Check LRU fill, lookup and eviction accounting for the two Linux jobs."""
from collections import defaultdict
from pathlib import Path
from random import Random

if not __debug__:
    raise RuntimeError("assertions required")

ROOT = Path(__file__).resolve().parent
DIGEST = "2db6b1701499c6898828939e8ae7ec5e11b73f8783ab965f6b3153cc02edb8dd"
N = 262144
HOT = 102 * (N // 128)


def check(folder, seeds, budgets, subset=slice(None)):
    assert (folder / "binary").read_text().split() == [DIGEST, "bcache"]
    lines = iter((folder / "lru").read_text().splitlines())
    for seed in seeds:
        for mib in Random(seed).sample(budgets, len(budgets))[subset]:
            for name in (("redis-server", "bcache") if seed % 2 else ("bcache", "redis-server")):
                assert next(lines).startswith(f"ready {name} ")
                label = f"{name} {mib} {seed}"
                assert next(lines) == "start " + label
                loaded = next(lines)
                assert loaded.startswith("loaded " + label + " ")
                size, evicted, used, rss = map(int, loaded.split()[4:])
                # DBSIZE precedes INFO stats. Eviction may continue between replies.
                assert 0 <= N - size <= evicted <= N and min(size, used, rss) > 0
                misses = hot_misses = 0
                for phase in range(4):
                    row = next(lines)
                    assert row.startswith(f"lru {label} {phase} ")
                    lost, hot, size, total, used, rss = map(int, row.split()[5:])
                    assert 0 <= hot <= HOT and 0 <= lost - hot <= N - HOT
                    misses += lost
                    hot_misses += hot
                    assert 0 < size <= N and total >= evicted and size + total == N + misses
                    assert min(used, rss) > 0
                    evicted = total
                yield mib, name, seed, misses, hot_misses, rss / 1024, size
    assert next(lines, None) is None


def report(jobs):
    samples = defaultdict(list)
    for job in jobs:
        for mib, name, seed, *values in check(*job):
            samples[mib, name].append(values)
    print("MiB server runs misses hot_misses hit_pct end_RSS_MiB_min_max end_keys_min_max")
    for (mib, name), rows in sorted(samples.items()):
        misses, hot, rss, keys = zip(*rows)
        hit = 100 * (1 - sum(misses) / (len(rows) * 4 * N))
        print(mib, name, len(rows), sum(misses), sum(hot), round(hit, 3),
              round(min(rss), 2), round(max(rss), 2), min(keys), max(keys))


BUDGETS = [24, 32, 40, 48, 56, 64, 80]
JOBS = {
    "initial": ((8941, 8942), [32, 48, 80], slice(None)),
    "sweep": ((8943, 8944), BUDGETS, slice(3)),
    "remaining": ((8943, 8944), BUDGETS, slice(3, None)),
}

if __name__ == "__main__":
    report([(ROOT / name, *args) for name, args in JOBS.items()])
