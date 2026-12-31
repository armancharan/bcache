from harness import *

size = 1048576
blocks = 6
rng = random.Random(492)
order = random.Random(209)


def run_trace(ids, gap, write=False):
    n = len(ids)
    req = b"".join(
        frame(b"SET", key(i), val(i ^ 1)) if write else frame(b"GET", key(i))
        for i in ids
    )
    res = ok * n if write else b"".join(bulk(val(i)) for i in ids)
    return req, res, (ct.c_uint64 * n)(), gap


def go(t):
    req, res, lat, gap = t
    n = len(lat)
    hits = lib.measure(n, req, len(req) // n, res, len(res) // n, lat, gap)
    assert hits >= 0, hits
    return hits


def park():
    until = time.monotonic() + 0.05
    while not lib.sleeping():
        assert time.monotonic() < until


with mapped() as (a, b):
    for i in range(0, size, 1024):
        exchange(
            b,
            b"".join(frame(b"SET", key(j), val(j)) for j in range(i, i + 1024)),
            ok * 1024,
        )
    assert b("DBSIZE") == b":%d" % size
    modes = [0, 1]
    for gap, n in [(-1, 0), (1000, 80), (10000, 16), (0, 32768)]:
        for shape in ["idle"] if gap < 0 else ["one", "small", "random", "set"]:
            for r in range(blocks):
                order.shuffle(modes)
                pool = rng.sample(
                    range(size),
                    {"idle": 1, "one": 1, "small": 256, "random": 1, "set": 1}[shape],
                )
                ids = (
                    rng.sample(range(size), n)
                    if shape in ("random", "set")
                    else rng.choices(pool, k=n)
                )
                warm = run_trace(pool, 0)
                trace = run_trace(ids, gap, shape == "set")
                for mode in modes:
                    lib.enable(mode)
                    with burst(a, 1, 64):
                        park()
                        go(warm)
                        park()
                        start = lib.wake_count()
                        cpu = usage(a)[0]
                        t = time.monotonic_ns()
                        if gap < 0:
                            time.sleep(0.2)
                            hits = 0
                        else:
                            hits = go(trace)
                        dt = time.monotonic_ns() - t
                        pct = 100 * (usage(a)[0] - cpu) / dt
                        wakes = lib.wake_count() - start
                    assert lib.commands() == len(pool) + n - hits
                    if gap > 0:
                        assert wakes == n - hits, (wakes, n, hits)
                    if shape == "one" and mode:
                        assert hits == n
                    if shape == "set":
                        for j in range(0, n, 1024):
                            batch = ids[j : j + 1024]
                            exchange(
                                b,
                                b"".join(frame(b"GET", key(i)) for i in batch),
                                b"".join(bulk(val(i ^ 1)) for i in batch),
                            )
                            exchange(
                                b,
                                b"".join(frame(b"SET", key(i), val(i)) for i in batch),
                                ok * len(batch),
                            )
                    print(
                        json.dumps(
                            [gap, shape, mode, r, hits, wakes, pct, dt, list(trace[2])]
                        ),
                        flush=True,
                    )
