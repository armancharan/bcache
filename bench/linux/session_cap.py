"""Run only disposable test servers under an isolated cgroup v2 limit."""
import json
from pathlib import Path
from contextlib import contextmanager
import random
import subprocess
import sys

if not __debug__:
    raise RuntimeError("assertions required")


def docker(*args, timeout=120):
    return subprocess.check_output(["docker", *args], text=True, timeout=timeout).strip()


@contextmanager
def container(image, binary, options, args):
    cid = docker("create", "--user", "1000:1000", "--workdir", "/tmp",
                 "--cap-drop=ALL", "--security-opt", "no-new-privileges",
                 *options, image, "/tmp/"+binary, *args)
    try:
        docker("cp", str(Path("bin")/binary), cid+":/tmp/"+binary)
        yield cid
    finally:
        docker("rm", "-f", cid)


def test(image, label, mib, size, seed, rate=0, requests=524288):
    budget = str(mib)+"m"
    options = ["--network", "none", "--cpuset-cpus", "1", "--memory", budget,
               "--memory-swap", budget]
    args = ["--bind", "127.0.0.1", "--port", "6379", "--save", ""]
    tag = "paced" if rate else "sessions"
    print("start", label, mib, size, seed, tag, rate, flush=True)
    with container(image, label, options, args) as s:
        docker("start", s)
        share = ["--network", "container:"+s, "--pid", "container:"+s, "--cpuset-cpus", "0,2"]
        args = ["6379", "4", "16", str(seed), "1", str(size)]
        if rate:
            args = ["6379", "5", "1", str(seed), "1", str(size), str(rate), str(requests)]
        with container(image, "flows", share, args) as c:
            maximum, swap = docker("exec", s, "cat", "/sys/fs/cgroup/memory.max",
                                   "/sys/fs/cgroup/memory.swap.max").split()
            assert int(maximum) == mib*1048576 and swap == "0"
            docker("start", c)
            rc = int(docker("wait", c, timeout=180))
            state = json.loads(docker("inspect", "-f", "{{json .State}}", s))
            if state["OOMKilled"]:
                assert rc and state["ExitCode"] == 137
                print("oom", label, mib, size, seed, tag, rate, flush=True)
                return
            assert rc == 0 and state["Running"], (state, docker("logs", c)[-200:])
            n, elapsed, p50, p99, cpu, *extra = map(int, docker("logs", c).split())
            assert elapsed > p99 >= p50 > 0 and cpu > 0
            if rate:
                service, lag = extra
                assert n == requests and elapsed >= (n-1)*1000000000//rate
                assert 0 < service <= p99 and 0 <= lag <= p99
            else:
                assert n == 262144 and not extra
            peak = int(docker("exec", s, "cat", "/sys/fs/cgroup/memory.peak"))
            if rate:
                print("paced", label, mib, size, seed, rate, peak, elapsed, p50, p99, cpu,
                      service, lag, flush=True)
                return
            print("verified", label, mib, size, seed, peak, elapsed, p50, p99, cpu, flush=True)


if __name__ == "__main__":
    image = docker("image", "inspect", "debian:trixie-slim", "--format", "{{.Id}}")
    print(image, flush=True)
    blocks = int(sys.argv[1])
    assert blocks > 0 and len(sys.argv) in (2, 3)
    if len(sys.argv) == 3:
        assert sys.argv[2] in ("paced", "refill")
        if sys.argv[2] == "paced":
            first, size, requests = 8121, 917504, 524288
            cases = [(256, rate) for rate in (32000, 64000, 96000)]
        else:
            first, size, requests = 8321, 1000064, 2097152
            cases = [(mib, 48000) for mib in (224, 256, 320)]
        for seed in range(first, first+blocks):
            rng = random.Random(seed)
            for mib, rate in rng.sample(cases, len(cases)):
                for label in rng.sample(["bcache", "redis-server"], 2):
                    test(image, label, mib, size, seed, rate, requests)
        sys.exit()
    for seed in range(9214, 9214+blocks):
        rng = random.Random(seed)
        cases = [(256, 786432), (256, 1048576), (320, 1048576)]
        for budget, size in rng.sample(cases, len(cases)):
            for label in rng.sample(["bcache", "redis-server"], 2):
                test(image, label, budget, size, seed)
