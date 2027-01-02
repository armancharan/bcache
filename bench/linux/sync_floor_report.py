"""Read sync_floor.py stdout or a timestamped Actions log on stdin."""
import csv
import statistics as st
import sys
from collections import defaultdict

FIELDS = ("block clients exchanges mode server sets_s p50_us p99_us p999_us "
          "syncs pipelines_per_sync raw_p999_us barrier_p50_us barrier_p999_us "
          "barrier_max_us outside_p999_us tail_overlap_pct barriers_ge_2ms").split()
MODES = ("plain", "disk", "ram", "paced", "stall")


def report(lines, out):
    data = defaultdict(dict)
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(FIELDS)
    for line in lines:
        row = line.split("Z ")[-1].split()
        if not row or row[0] != "floor":
            continue
        block, clients, n, mode, name, *values = row[1:]
        assert len(row) == len(FIELDS)+1 and mode in MODES and name in ("bcache", "redis")
        entries = data[int(clients), int(n), mode, name]
        assert int(block) not in entries
        entries[int(block)] = [float(x) for x in values if x != "NA"]
        writer.writerow(row[1:])
    assert data
    print("clients n mode server blocks medians in CSV order | p999 range | wins vs peer", file=sys.stderr)
    for clients, n in sorted({k[:2] for k in data}):
        blocks = data[clients, n, "plain", "bcache"].keys()
        assert blocks and blocks == set(range(len(blocks)))
        for mode in MODES:
            for name, peer in (("bcache", "redis"), ("redis", "bcache")):
                runs = data[clients, n, mode, name]
                other = data[clients, n, mode, peer]
                assert runs.keys() == blocks == other.keys()
                assert all(len(v) == (4 if mode == "plain" else 13) for v in runs.values())
                tails = [r[3] for r in runs.values()]
                print(clients, n, mode, name, len(blocks),
                      *(round(st.median(col), 2) for col in zip(*runs.values())),
                      "|", min(tails), max(tails), "|",
                      sum(v[3] < other[i][3] for i, v in runs.items()), file=sys.stderr)


if __name__ == "__main__":
    report(sys.stdin, sys.stdout)
