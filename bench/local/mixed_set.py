"""Measure concurrent TCP GETs while the local SET producer cycles 256 keys."""

import math
from harness import *

if sys.flags.optimize:
    raise RuntimeError("checks require assertions")
current = os.getenv("BIN", "bcache")
results = {"single": ([], []), "double": ([], [])}

os.environ["SPIN"] = "0"
os.environ["BANK_WAIT"] = "100000"
n = 65536
sets = b"".join(frame(b"SET", key(i % 256), val(i + 100000)) for i in range(n))
order = random.Random(17)
for r in range(8):
    for mode in order.sample(list(results), 2):
        os.environ["BIN"] = (
            current if mode == "double" else os.getenv("SINGLE", current)
        )
        os.environ["BANK_MARK"] = "128" if mode != "single" else ""
        with mapped(True) as (a, b), cf.ThreadPoolExecutor(1) as pool:
            lib.enable(2)
            ts = (ct.c_uint64 * (n * 2))()
            load(b.socket)
            lat = []
            last = 0
            with burst(a, 1, 64):
                end = time.monotonic() + 0.1
                while not lib.grant_open():
                    assert time.monotonic() < end
                start = time.monotonic_ns()
                job = pool.submit(
                    lib.set_trial, 1, n, 0, sets, len(sets) // n, b"", 0, b"", 0, ts
                )
                while not job.done():
                    t = time.monotonic_ns()
                    seen = int(b("GET key:00000000"), 16)
                    lat.append(time.monotonic_ns() - t)
                    assert seen >= last and (seen == 0 or (seen - 100000) % 256 == 0)
                    last = seen
                assert job.result() >= 0 and lat
            elapsed = time.monotonic_ns() - start
            exchange(
                b,
                b"".join(frame(b"GET", key(i)) for i in range(256)),
                b"".join(bulk(val(100000 + n - 256 + i)) for i in range(256)),
            )
            results[mode][0].append(n * 1e9 / elapsed)
            results[mode][1].extend(lat)
for mode, (rate, lat) in results.items():
    print(
        mode,
        "SET/s",
        round(st.median(rate)),
        "TCP reads",
        len(lat),
        "median/p99 us",
        st.median(lat) / 1000,
        sorted(lat)[math.ceil(0.99 * len(lat)) - 1] / 1000,
    )
