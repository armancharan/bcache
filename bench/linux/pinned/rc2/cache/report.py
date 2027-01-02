"""Validate two RC2 cache jobs and show throughput, RSS and latency medians."""
from collections import defaultdict
from pathlib import Path
from statistics import median

if not __debug__:
    raise RuntimeError("assertions required")

ROOT = Path(__file__).resolve().parent
DIGEST = "2db6b1701499c6898828939e8ae7ec5e11b73f8783ab965f6b3153cc02edb8dd"
SERVERS = ("candidate", "redis")
SINGLE = {(n, ex, cmd, depth) for n, ex in [(8, 0), (128, 0), (128, 1)]
          for cmd, depth in [("get", 1), ("set", 1), ("get", 16), ("set", 16),
                             ("mixed", 16), ("set", 256)]}
FIFTY = {(128, 0, op, depth) for op in ("get", "set") for depth in (1, 16, 256)}


def read(path):
    single = path.name == "single"
    extended = path.parent.name.startswith("long-")
    data = defaultdict(dict)
    lines = iter(path.read_text().splitlines())
    assert next(lines).startswith("placement ")
    for line in lines:
        tag, block, *fields = line.split()
        if single:
            assert tag in ("cache", "transport")
            server = fields.pop(0) if tag == "cache" else "replay"
            assert (server in SERVERS) == (tag == "cache")
            length, ex, cmd, width, count, elapsed, tail, *memory = fields
            depth = int(width)
            assert int(count) == (8192 if depth == 1 else 65536)
            assert int(elapsed) > int(tail) > 0 and len(memory) == int(tag == "cache")
            rss = int(memory[0]) if memory else None
            rate = int(count) * 1e9 / int(elapsed)
            p99 = int(tail) / 1000
        else:
            assert tag == "client50"
            server, cmd, width, calls, speed, tail, mem, cpu, client = fields
            length, ex, depth = 128, 0, int(width)
            wanted = 65536 if depth == 1 else 262144
            if extended:
                wanted *= 4 if depth == 1 else 8
            assert wanted <= int(calls) <= wanted + 50 * depth
            assert min(float(cpu), float(client)) > 0
            rate, p99, rss = float(speed), float(tail) * 1000, int(mem)
        assert rate > 0 and p99 > 0 and (rss is None or rss > 0)
        case = int(length), int(ex), cmd.lower(), depth
        group = data[case, server]
        assert int(block) not in group
        group[int(block)] = rate, rss, p99
    servers = (*SERVERS, "replay") if single else SERVERS
    cases = SINGLE if single else FIFTY
    assert set(data) == {(case, server) for case in cases for server in servers}
    assert all(set(group) == set(range(7)) for group in data.values())
    return data, cases


def report(folder):
    assert (folder / "binary").read_text().split() == [DIGEST, "bcache"]
    names = ("fifty",) if folder.name.startswith("long-") else ("single", "fifty")
    for name in names:
        data, cases = read(folder / name)
        print(folder.name, name, "bytes EX op depth | ops/s MiB p99_us (bcache then Redis)"
              " | speed RSS_fraction joint_wins replay_vs_redis")
        for case in sorted(cases):
            a, b = (data[case, s] for s in SERVERS)
            x, y = [[median(col) for col in zip(*g.values())] for g in (a, b)]
            wins = sum(a[i][0] > b[i][0] and a[i][1] < b[i][1] for i in a)
            replay = "-"
            if name == "single":
                replay = round(median(v[0] for v in data[case, "replay"].values()) / y[0], 3)
            def display(row):
                return round(row[0]), round(row[1] / 1024, 2), round(row[2], 2)
            print(*case, "|", *display(x), "|", *display(y), "|",
                  round(x[0]/y[0], 3), round(x[1]/y[1], 3), wins, replay)


if __name__ == "__main__":
    for job in ("first", "second", "long-first", "long-second"):
        report(ROOT / job)
