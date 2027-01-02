"""Convert complete mixed sync blocks to CSV and paired summaries."""

import csv
import sys
from collections import defaultdict
from statistics import median

FIELDS = (
    "mode block build writers shared op count ops_s p50_us p99_us p999_us syncs "
    "sync_p50_us sync_p99_us sync_p999_us sync_max_us tail_sync_fraction"
).split()
BUILDS = ("base", "copy", "target", "redis")
CASES = [(10, 1), (10, 0), (25, 0)]


def parse(lines):
    data = defaultdict(dict)
    rows = []
    for line in lines:
        row = line.split("Z ")[-1].split()
        if not row or row[0] != "sample":
            continue
        if len(row) != len(FIELDS) + 1:
            raise ValueError(line)
        _, mode, i, build, n, shared, op, *values = row
        entries = data[mode, int(n), int(shared), build, op]
        if int(i) in entries:
            raise ValueError("duplicate sample: " + line)
        entries[int(i)] = dict(zip(FIELDS[6:], map(float, values)))
        rows.append(row[1:])
    modes = sorted({key[0] for key in data})
    blocks = sorted({i for entries in data.values() for i in entries})
    expected = {
        (m, n, s, b, o)
        for m in modes
        for n, s in CASES
        for b in BUILDS
        for o in ("get", "set")
    }
    if (
        not blocks
        or blocks != list(range(len(blocks)))
        or data.keys() != expected
        or any(sorted(d) != blocks for d in data.values())
    ):
        raise ValueError("missing or inconsistent blocks")
    return rows, data, modes, blocks


def report(lines, out):
    rows, data, modes, blocks = parse(lines)
    w = csv.writer(out, lineterminator="\n")
    w.writerow(FIELDS)
    w.writerows(rows)
    print(
        "mode writers shared build op blocks median_ops_s median_p999_us sync_p999_us tail_sync_pct paired_rate_pct paired_p999_pct rate_wins latency_wins",
        file=sys.stderr,
    )
    for key in sorted(data):
        m, n, s, b, o = key
        entries = data[key]
        baseline = data[m, n, s, "base", o]

        def mid(field):
            return median(v[field] for v in entries.values())

        def changes(field):
            return [100 * (entries[i][field] / baseline[i][field] - 1) for i in blocks]

        rate = changes("ops_s")
        tail = changes("p999_us")
        values = [
            mid("ops_s"),
            mid("p999_us"),
            mid("sync_p999_us"),
            100 * mid("tail_sync_fraction"),
            median(rate),
            median(tail),
        ]
        print(
            *key,
            len(blocks),
            *[round(v, 2) for v in values],
            sum(r > 0 for r in rate),
            sum(t < 0 for t in tail),
            file=sys.stderr
        )


if __name__ == "__main__":
    report(sys.stdin, sys.stdout)
