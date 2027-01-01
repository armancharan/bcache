"""Summarize paired cache_mix samples. Reject missing or duplicated comparisons."""
import csv
import sys
from collections import defaultdict
from statistics import median

rows = defaultdict(dict)
with open(sys.argv[1], newline="") as f:
    for row in csv.DictReader(f):
        case = (int(row["value_bytes"]), int(row["expiry"]), row["command"], int(row["pipeline"]))
        group = rows[case, row["arch"], row["server"]]
        block = int(row["block"])
        if block in group:
            raise ValueError(f"duplicate block in {row}")
        group[block] = (int(row["commands"])*1000/int(row["elapsed_ns"]),
                        int(row["rss_kib"]), int(row["p99_batch_ns"]))
cases = sorted({k for k, _, _ in rows})
hosts = sorted({host for _, host, _ in rows}, reverse=True)
candidate = sys.argv[2]
reference = sys.argv[3] if len(sys.argv) > 3 else "redis"
blocks = int(sys.argv[4]) if len(sys.argv) > 4 else 5
if blocks not in (5, 9):
    raise ValueError("expected five or nine blocks")
if len(cases) != 18 or not hosts or candidate == reference:
    raise ValueError("expected all 18 cases and a distinct candidate")


def metrics(case, host):
    a, b = [rows[case, host, name] for name in (candidate, reference)]
    if set(a) != set(b) or set(a) != set(range(blocks)):
        raise ValueError(f"incomplete blocks for {host} {case}")
    speed, rss, p99 = [median(x[j] for x in a.values())/median(x[j] for x in b.values())
                       for j in range(3)]
    wins = sum(a[i][0] > b[i][0] and a[i][1] < b[i][1] for i in a)
    return speed, rss, p99, wins


print("| Bytes | EX | Command | Depth |", *[f"{h} speed | RSS | Wins |" for h in hosts])
print("|---:|---|---|---:|" + "---:|---:|---:|"*len(hosts))
for case in cases:
    size, ex, cmd, depth = case
    cells = []
    for h in hosts:
        speed, rss, _, wins = metrics(case, h)
        cells.append(f"{speed:.3f}× | {rss:.1%} | {wins}/{blocks} |")
    print(f"| {size} | {'yes' if ex else 'no'} | {cmd.upper()} | {depth} |", *cells)

for host in hosts:
    values = [metrics(case, host) for case in cases]
    print(host, candidate, "vs", reference,
          *[f"{name} {median(v[i] for v in values):.4f}×"
            for i, name in enumerate(("throughput", "RSS", "batch p99"))])

for label, check in [
    ("Faster and smaller", lambda s, r, p, w: s > 1 and r < 1),
    ("At least 2× and smaller", lambda s, r, p, w: s >= 2 and r < 1),
    ("Conservative", lambda s, r, p, w: s >= 1.05 and r < 1 and p <= 1 and 5*w >= 4*blocks),
]:
    print(label, *[f"{'+'.join(group)} {sum(all(check(*metrics(k, h)) for h in group) for k in cases)}/18"
                   for group in [[h] for h in hosts] + [hosts]])
