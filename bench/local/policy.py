"""Compare fixed modes with a per-session hit-rate decision."""

from harness import *

size = 1048576
rng = random.Random(492)
order = random.Random(209)
# A cold prefix followed by hot keys tests the cost of a wrong decision.
phases = ["random", "hot", "random", "hot"] if "--shift" not in sys.argv else ["shift"]
with mapped() as (a, b):
    for i in range(0, size, 1024):
        exchange(
            b,
            b"".join(frame(b"SET", key(j), val(j)) for j in range(i, i + 1024)),
            ok * 1024,
        )
    assert b("DBSIZE") == b":%d" % size
    n = 8192
    for rep in range(6):
        for shape in phases:
            for turn in range(
                random.Random(239 + rep * 71 + len(shape)).randint(7, 17)
            ):
                ids = (
                    rng.sample(range(size), n)
                    if shape == "random"
                    else rng.choices(range(256), k=n)
                )
                if shape == "shift":
                    ids[:512] = rng.sample(range(256, size), 512)
                req = b"".join(frame(b"GET", key(i)) for i in ids)
                ans = b"".join(bulk(val(i)) for i in ids)
                lat = (ct.c_uint64 * n)()
                modes = ["off", "on", "auto"]
                order.shuffle(modes)
                for m in modes:
                    on = m != "off"
                    lib.enable(int(on))
                    start = time.monotonic_ns()
                    w, z = len(req) // n, len(ans) // n
                    # Decide once. Change modes only by closing the whole session, so
                    # outstanding readers can never observe an unmaintained mirror.
                    k = 512 if m == "auto" else n
                    with burst(a, 1, 64):
                        hits = lib.measure(k, req, w, ans, z, lat, 0)
                        assert hits >= 0
                        switch = k < n and hits < k // 8
                        if k < n and not switch:
                            more = lib.measure(
                                n - k, req[k * w :], w, ans[k * z :], z, lat, 0
                            )
                            assert more >= 0
                            hits += more
                    commands = lib.commands()
                    if switch:
                        lib.enable(0)
                        with burst(a, 1, 64):
                            assert (
                                lib.measure(
                                    n - k, req[k * w :], w, ans[k * z :], z, lat, 0
                                )
                                == 0
                            )
                        commands += lib.commands()
                    elapsed = time.monotonic_ns() - start
                    assert hits >= 0 and commands + hits == n
                    print(
                        json.dumps([rep, shape, turn, m, switch, n, hits, elapsed]),
                        flush=True,
                    )
