"""Run with BIN set to the server under test. One invocation is one block."""

from harness import *

rng = random.Random(int(sys.argv[1]))
width = int(sys.argv[2]) if len(sys.argv) > 2 else 8
assert width >= 8
with mapped() as (a, b):
    load(b.socket)
    lib.enable(1)

    def trace(ids):
        requests = b"".join(frame(b"GET", key(i)) for i in ids)
        replies = b"".join(bulk(val(i)) for i in ids)
        return requests, replies, (ct.c_uint64 * len(ids))()

    def read_many(batch, delay):
        req, ans, lat = batch
        n = len(lat)
        hits = lib.measure(n, req, len(req) // n, ans, len(ans) // n, lat, delay)
        assert hits >= 0, hits
        return hits

    warm = trace(range(256))
    for gap, n, stride in [(1000, 80, 1), (0, 4096, 64), (0, 512, 1)]:
        batches = [trace(rng.choices(range(256), k=stride)) for _ in range(n // stride)]
        writes = [
            frame(b"SET", b"unrelated", val(j).ljust(width, b"x"))
            for j in range(len(batches))
        ]
        with burst(a, 1, 64):
            read_many(warm, 0)
            until = time.monotonic() + 0.05
            while not lib.sleeping():
                assert time.monotonic() < until
            start_wakes = lib.wake_count()
            cpu = usage(a)[0]
            hits = 0
            tcp = []
            start = time.monotonic_ns()
            for wire, batch in zip(writes, batches):
                t = time.monotonic_ns()
                exchange(b, wire, ok)
                tcp.append(time.monotonic_ns() - t)
                hits += read_many(batch, gap)
            total = time.monotonic_ns() - start
            used = usage(a)[0] - cpu
            wakes = lib.wake_count() - start_wakes
        assert lib.commands() == 256 + n - hits
        assert b("GET unrelated") == val(len(writes) - 1).ljust(width, b"x")
        print(
            json.dumps(
                [
                    gap,
                    stride,
                    hits,
                    wakes,
                    total,
                    used,
                    tcp,
                    [v for _, _, lat in batches for v in lat],
                ]
            ),
            flush=True,
        )
