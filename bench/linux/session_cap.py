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


def test(image, label, mib, size, seed):
    budget = str(mib)+"m"
    options = ["--network", "none", "--cpuset-cpus", "1", "--memory", budget,
               "--memory-swap", budget]
    args = ["--bind", "127.0.0.1", "--port", "6379", "--save", ""]
    print("start", label, mib, size, seed, flush=True)
    with container(image, label, options, args) as s:
        docker("start", s)
        share = ["--network", "container:"+s, "--pid", "container:"+s, "--cpuset-cpus", "0,2"]
        args = ["6379", "4", "16", str(seed), "1", str(size)]
        with container(image, "flows", share, args) as c:
            maximum, swap = docker("exec", s, "cat", "/sys/fs/cgroup/memory.max",
                                   "/sys/fs/cgroup/memory.swap.max").split()
            assert int(maximum) == mib*1048576 and swap == "0"
            docker("start", c)
            rc = int(docker("wait", c))
            state = json.loads(docker("inspect", "-f", "{{json .State}}", s))
            if state["OOMKilled"]:
                assert rc and state["ExitCode"] == 137
                print("oom", label, mib, size, seed, flush=True)
                return
            assert rc == 0 and state["Running"], (state, docker("logs", c)[-200:])
            n, elapsed, p50, p99, cpu = map(int, docker("logs", c).split())
            assert n == 262144 and elapsed > p99 >= p50 > 0 and cpu > 0
            peak = int(docker("exec", s, "cat", "/sys/fs/cgroup/memory.peak"))
            print("verified", label, mib, size, seed, peak, elapsed, p50, p99, cpu, flush=True)


if __name__ == "__main__":
    image = docker("image", "inspect", "debian:trixie-slim", "--format", "{{.Id}}")
    print(image, flush=True)
    for seed in range(9214, 9214+int(sys.argv[1])):
        rng = random.Random(seed)
        cases = [(256, 786432), (256, 1048576), (320, 1048576)]
        for budget, size in rng.sample(cases, len(cases)):
            for label in rng.sample(["bcache", "redis-server"], 2):
                test(image, label, budget, size, seed)
