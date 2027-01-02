"""Audit six server lifetimes, each with twelve consecutive refill windows."""
from pathlib import Path
from statistics import median
import re
import sys

if not __debug__:
    raise RuntimeError("assertions required")

ROOT = Path(__file__).resolve().parent
DIGEST = "2db6b1701499c6898828939e8ae7ec5e11b73f8783ab965f6b3153cc02edb8dd"


def lifetime(lines, server, cap, seed):
    assert next(lines) == f"start {server} {cap} 1000064 {seed} paced 48000"
    tails = []
    for window in range(1, 13):
        prefix = f"window {server} {cap} {seed} {window} 2097152 "
        row = next(lines)
        assert row.startswith(prefix)
        metrics = row[len(prefix):]
        elapsed, p50, p99, cpu, service, lag = map(int, metrics.split())
        assert elapsed >= 2097151 * 10**9 // 48000 and cpu > 0
        assert elapsed > p99 >= max(p50, service, lag)
        assert min(p50, service) > 0 and lag >= 0
        tails.append(p99 / 1000)
    prefix = f"paced {server} {cap} 1000064 {seed} 48000 "
    summary = next(lines)
    assert summary.startswith(prefix)
    peak, last = summary[len(prefix):].split(" ", 1)
    assert last == metrics and int(peak) > 0
    return server, cap, seed, int(peak) / 2**20, median(tails), max(tails)


def read(data):
    lines = iter(data.splitlines())
    assert re.fullmatch(r"sha256:[a-f0-9]{64}", next(lines))
    results = []
    for seed, order in [(8751, ("bcache", "redis-server")), (8752, ("redis-server", "bcache"))]:
        for server in order:
            results.append(lifetime(lines, server, 320, seed))
        results.append(lifetime(lines, "bcache", 224, seed))
    assert next(lines, None) is None
    return results


if __name__ == "__main__":
    if len(sys.argv) == 1:
        assert (ROOT / "binary").read_text().split() == [DIGEST, "bcache"]
        path = ROOT / "cycles"
    else:
        path, = map(Path, sys.argv[1:])
        print("External log. Executable identity unchecked.")
    results = read(path.read_text())
    print("server cap_MiB seed peak_MiB median_window_p99_us worst_window_p99_us")
    for server, cap, seed, peak, typical, worst in results:
        print(server, cap, seed, f"{peak:.2f}", f"{typical:.2f}", f"{worst:.2f}")
