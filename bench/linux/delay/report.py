"""Summarise the two archived network experiments, including the failed job."""
from pathlib import Path
import json
import re
from statistics import median

if not __debug__:
    raise RuntimeError("run with assertions enabled")

DIGEST = "2db6b1701499c6898828939e8ae7ec5e11b73f8783ab965f6b3153cc02edb8dd"
SERVERS = ("bcache", "redis")
ROOT = Path(__file__).resolve().parent


def read(path, seeds, delay):
    text = path.read_text()
    if path.parent.name == "confirmation":
        qdisc, = json.loads(text.splitlines()[0])
        assert qdisc["kind"] == ("netem" if delay else "noqueue")
        if delay:
            assert qdisc["options"]["delay"]["delay"] == 0.000249984
    if delay:
        assert len(re.findall(r"^qdisc netem .*delay 249us\s*$", text, re.M)) == 2
        assert re.search(r"Sent [1-9][0-9]+ bytes .*dropped 0,", text)
    else:
        assert "netem" not in text and "qdisc noqueue" in text
    placement, = [line for line in text.splitlines() if line.startswith("placement ")]
    rows = {}
    for line in text.splitlines():
        if not line.startswith("sessions "):
            continue
        _, seed, count, depth, server, *values = line.split()
        n, elapsed, p50, p99, cpu, rss, pss, high = map(int, values)
        assert count == "1048576" and n == 262144 and rss >= pss > 0 and high > 0
        assert elapsed > p99 >= p50 > delay * 2000 and cpu > 0
        key = int(seed), int(depth), server
        assert key not in rows
        rows[key] = n * 1e9 / elapsed, p50 / 1000, p99 / 1000, rss / 2**20, cpu / n
    assert set(rows) == {(i, d, s) for i in seeds for d in (1, 16) for s in SERVERS}
    return placement, rows


def report(folder, start):
    assert (folder / "binary").read_text().split() == [DIGEST, "bcache"]
    seeds = range(start, start + 7)
    placement, control = read(folder / "delay-0", seeds, 0)
    other, delayed = read(folder / "delay-250", seeds, 249)
    assert placement == other
    print(folder.name, placement)
    print("added_us depth server ops/s p50_us p99_us RSS_MiB CPU_ns/op")
    for delay, rows in ((0, control), (249, delayed)):
        for depth in (1, 16):
            for name in SERVERS:
                columns = zip(*(rows[i, depth, name] for i in seeds))
                print(delay, depth, name, *(round(median(c), 2) for c in columns))
            ratios = [rows[i, depth, "bcache"][0] / rows[i, depth, "redis"][0] for i in seeds]
            print("paired throughput ratio median/min/max",
                  *(round(f(ratios), 4) for f in (median, min, max)))


if __name__ == "__main__":
    report(ROOT / "exploratory", 2870)
    report(ROOT / "confirmation", 2900)
