"""Summarize complete, paired renewal_cost samples from a CSV."""
import csv
from statistics import median
import sys

cases = {"get1", "set1", "get16", "set16", "mixed16", "set256"}
builds = {
    "trial": ("base", "current", "compact", "gather", "inline", "redis"),
    "confirm": ("base", "current", "gather", "short", "redis"),
    "repeat": ("current", "sham", "gather", "redis"),
    "arm": ("base", "current", "gather", "redis"),
}
samples = {}
with open(sys.argv[1], newline="") as f:
    for row in csv.DictReader(f):
        run, name, block = row["run"], row["build"], int(row["block"])
        case = row["command"] + row["depth"]
        n = int(row["commands"])
        key = run, name, case, block
        if key in samples or n != (8192 if row["depth"] == "1" else 65536):
            raise ValueError(row)
        samples[key] = (n*1000/int(row["elapsed_ns"]), int(row["batch_p99_ns"])/1000,
                        int(row["rss_kib"])/1024, int(row["main_cpu_ns"])/n)

blocks = range(9)
expected = {(run, name, case, b) for run, names in builds.items()
            for name in names for case in cases for b in blocks}
if samples.keys() != expected:
    raise ValueError("missing or unexpected comparison")

print("run case build M/s batch_p99_us RSS_MiB main_ns/op wins_vs_current paired_speed")
for run, names in builds.items():
    for case in sorted(cases):
        for name in names:
            rows = [samples[run, name, case, b] for b in blocks]
            ratios = [r[0]/samples[run, "current", case, b][0] for b, r in enumerate(rows)]
            print(run, case, name, *(f"{median(col):.3f}" for col in zip(*rows)),
                  sum(x > 1 for x in ratios), f"{median(ratios):.3f}")
