"""Measure the Django session API, including client and Python costs."""
from hashlib import sha256
from importlib.metadata import version
import os
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from cart import override_settings, s
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache

COUNT = 131072
REQUESTS = 32768
BATCH = 256


def record(i, lines, visits):
    return {"owner": i, "visits": visits,
            "items": [(f"sku-{i:06d}-{j:02d}", 1 + j % 4) for j in range(lines)]}


def rss(pid):
    data = Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
    value, = [int(row.split()[1]) for row in data if row.startswith("Rss:")]
    return value


def exercise(server, label, seed, lines):
    ids = [sha256(f"{seed}-{i}".encode()).hexdigest()[:32] for i in range(COUNT)]
    keys = [SessionStore(session_key=k).cache_key for k in ids]
    visits = [1] * COUNT
    for first in range(0, COUNT, BATCH):
        data = {keys[i]: record(i, lines, 1) for i in range(first, first + BATCH)}
        assert not cache.set_many(data, timeout=3600)
    assert server.dbsize() == COUNT
    pid = int(server.info("server")["process_id"])
    before = rss(pid)
    example = cache.make_key(keys[0])
    width = server.strlen(example)
    assert width > 0 and 0 < server.pttl(example) <= 3600000
    rng = Random(seed)
    schedule = [(rng.randrange(COUNT), rng.randrange(5) == 0) for _ in range(REQUESTS)]
    reads, writes = [], []
    for i, write in schedule:
        start = perf_counter_ns()
        session = SessionStore(session_key=ids[i])
        previous = session["visits"]
        if write:
            session["visits"] = previous + 1
            session.save()
        elapsed = perf_counter_ns() - start
        assert previous == visits[i] and session["owner"] == i
        visits[i] += int(write)
        (writes if write else reads).append(elapsed)
    after = rss(pid)
    assert server.dbsize() == COUNT
    for first in range(0, COUNT, BATCH):
        actual = cache.get_many(keys[first:first+BATCH])
        assert actual == {keys[i]: record(i, lines, visits[i]) for i in range(first, first+BATCH)}
    assert server.dbsize() == COUNT
    for op, samples in (("read", reads), ("edit", writes)):
        samples.sort()
        print("cart", label, seed, lines, len(example), width, before, after, op,
              len(samples), samples[len(samples)//2], samples[len(samples)*99//100], flush=True)


def main():
    print("Django", version("Django"), "redis-py", version("redis"), flush=True)
    cpus = sorted(os.sched_getaffinity(0))
    def siblings(cpu):
        return Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text()
    peer = next(c for c in cpus if siblings(c) != siblings(cpus[0]))
    print("client", cpus[0], "server", peer, flush=True)
    for seed in (9121, 9122, 9123, 9124):
        for lines in Random(seed).sample([1, 8, 96], 3):
            order = [s.REDIS, s.CANDIDATE]
            if seed % 2 == 0:
                order.reverse()
            for binary in order:
                os.sched_setaffinity(0, {peer})
                with TemporaryDirectory() as tmp, s.running(binary, Path(tmp)) as server:
                    os.sched_setaffinity(0, {cpus[0]})
                    port = server.connection_pool.connection_kwargs["port"]
                    config = {"BACKEND": "django.core.cache.backends.redis.RedisCache",
                              "LOCATION": f"redis://127.0.0.1:{port}/0"}
                    with override_settings(CACHES={"default": config}):
                        exercise(server, Path(binary).name, seed, lines)


if __name__ == "__main__":
    main()
