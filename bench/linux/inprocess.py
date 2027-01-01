"""Replay the single-port SET traces against real servers without a router."""
from contextlib import contextmanager
import ctypes as ct
import os
from pathlib import Path
import random
import time

from endpoint import cpus, run, trace
from shards import workers, servers

if not __debug__:
    raise RuntimeError("requires assertions")

# Include all threads (even short-lived carriers). schedstat on the leader
# alone would hide parallel CPU. Sample leader time separately for diagnosis.
clock_id = ct.CDLL(None).clock_getcpuclockid
clock_id.argtypes = [ct.c_int, ct.POINTER(ct.c_int)]
clock_id.restype = ct.c_int
samples = []


def process_cpu(entries):
    (pid, _, _), = entries
    clock = ct.c_int()
    assert clock_id(pid, ct.byref(clock)) == 0
    samples.append(int(Path(f"/proc/{pid}/schedstat").read_text().split()[0]))
    return [time.clock_gettime_ns(clock.value)]


@contextmanager
def launch(name, count, window, width):
    assert count == 1 and window == 0
    # Inherit the same affinity at exec, before any thread pool starts.
    os.sched_setaffinity(0, cpus[:width])
    try:
        with workers(name, 1) as entries:
            os.sched_setaffinity(0, {cpus[-1]})
            yield entries[0][1], entries, None
    finally:
        os.sched_setaffinity(0, {cpus[-1]})


def main():
    names = os.getenv("MODES", "bcache redis pages probes inline").split()
    for name in names:
        if name not in servers:
            servers[name] = os.path.abspath(name)
    print("placement", cpus, flush=True)
    width = int(os.getenv("WIDTH", "2"))
    assert 1 <= width < len(cpus)
    os.sched_setaffinity(0, {cpus[-1]})
    for block in range(int(os.getenv("BLOCKS", "5"))):
        rng = random.Random(6189+block)
        for depth, ex in rng.sample([(256, 0), (256, 1), (1, 0)], 3):
            data = trace(block, depth, ex)
            for name in rng.sample(names, len(names)):
                samples.clear()
                n, elapsed, p99, total, _, _, client, rss, pss = run(
                    name, 1, 0, depth, ex, data, width, launch=launch, clock=process_cpu)
                assert len(samples) == 2 and total > 0
                print("inproc", block, name, width, depth, ex, n, elapsed, p99,
                      total, samples[1]-samples[0], client, rss, pss, flush=True)


if __name__ == "__main__":
    main()
