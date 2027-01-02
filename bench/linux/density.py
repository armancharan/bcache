"""Compare fresh-process RSS at equal logical contents, then 80/20 traffic."""
import os
from pathlib import Path
import random
import shutil
import subprocess

from harness import server

if not __debug__:
    raise RuntimeError("assertions required")


def rss(pid):
    for row in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
        if row.startswith("Rss:"):
            return int(row.split()[1])*1024
    raise ValueError(pid)


def run(label, binary, kind, keys, fields, seed):
    os.sched_setaffinity(0, {cpus[-1]})
    with server(binary) as (s, c):
        os.sched_setaffinity(0, {cpus[0]})
        empty = rss(s.pid)
        args = ["./density", s.port, s.pid, kind, keys, fields, seed]
        with subprocess.Popen(list(map(str, args)), stdout=subprocess.PIPE,
                              stdin=subprocess.PIPE, text=True) as p:
            try:
                def sample():
                    assert p.stdout.readline() == "sample\n"
                    assert c("DBSIZE") == b":%d" % keys
                    mem = rss(s.pid)
                    p.stdin.write("\n")
                    p.stdin.flush()
                    return mem
                loaded = sample()
                n, elapsed, cpu, p99 = map(int, p.stdout.readline().split())
                mixed = sample()
                if key_sweep:
                    costs = list(map(int, p.stdout.readline().split()))
                    assert len(costs) == 4 and min(costs) > 0
                assert p.wait(timeout=120) == 0
            finally:
                if p.poll() is None:
                    p.kill()
        assert n == 262144 and elapsed > p99 > 0 and cpu > 0
        info = dict(row.split(b":",1) for row in c("INFO stats").splitlines() if b":" in row)
        assert int(info[b"evicted_keys"]) == int(info[b"expired_keys"]) == 0
        if key_sweep:
            assert c("DBSIZE") == b":0"
            print("lifecycle", seed, label, kind, keys, fields, *costs, flush=True)
        elif kind == 2:
            assert 0 < int(c("TTL obj:00000000")[1:]) <= 3600
        print("density", seed, label, kind, keys, fields, empty, loaded, mixed,
              n, elapsed, cpu, p99, flush=True)


cpus = sorted(os.sched_getaffinity(0))
assert len(cpus) >= 2
programs = {name: shutil.which("redis-server") if name == "redis" else "./"+name
            for name in os.getenv("BUILDS","base bcache redis").split()}
cases = [(k, 393216 if k < 2 else 196608 if k == 2 else 49152, 1) for k in range(4)]
cases += [(k, 98304, 8) for k in range(4, 8)]
cases += [(k, 768, 1024) for k in range(4, 7)]
key_sweep = os.getenv("KEY_SWEEP") == "1"
if key_sweep:
    cases = [(k, n, 1) for k in (0, 1) for n in (131072, 196608, 393216, 524288)]
    cases += [(k, 98304, 8) for k in range(4, 9)]
elif os.getenv("COMPACT_SWEEP") == "1":
    cases = [(0, 393216, 1)] + [(k, 98304, 8) for k in range(4, 8)]
    cases += [(5, 12288, 64), (5, 6144, 128),
              (8, 98304, 8), (8, 24576, 64), (8, 12288, 128), (8, 3072, 512),
              (9, 12288, 128), (9, 3072, 512), (10, 12288, 128)]
elif os.getenv("MEMBER_SWEEP") == "1":
    sizes = [(768, 640), (512, 1024), (384, 1536), (192, 3072), (64, 8192)]
    cases = [(k, keys, fields) for k in (4, 5) for keys, fields in sizes]
for i in range(int(os.getenv("BLOCKS", "5"))):
    seed = int(os.getenv("SEED", "5137"))+i
    rng = random.Random(seed)
    for case in rng.sample(cases, len(cases)):
        for label in rng.sample(list(programs), len(programs)):
            run(label, programs[label], *case, seed)
