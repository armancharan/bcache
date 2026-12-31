"""One producer. Verify each synchronous SET via GET and read back over TCP."""

from harness import *
import math


def report():
    groups = {}
    for line in sys.stdin:
        gap, r, mode, hits, wakes, elapsed, cpu, ts = json.loads(line)
        a, b, h, c, rate, w = groups.setdefault((gap, mode), ([], [], [], [], [], []))
        n = len(ts) // 2
        a.extend(ts[::2])
        b.extend(ts[1::2])
        h.append(hits / n)
        c.append(cpu / n)
        rate.append(n * 1e9 / elapsed)
        w.append(wakes)
    print("gap mode SET50/99/99.9 GET50/99 (ns) hit% server_ns/pair pairs/s wakes")
    for (gap, m), (a, b, h, c, rate, w) in sorted(groups.items()):
        a.sort()
        b.sort()
        print(
            gap,
            m,
            *(a[math.ceil(len(a) * p) - 1] for p in (0.5, 0.99, 0.999)),
            *(b[math.ceil(len(b) * p) - 1] for p in (0.5, 0.99)),
            round(st.mean(h) * 100, 2),
            round(st.median(c)),
            round(st.median(rate)),
            st.median(w),
        )


if __name__ == "__main__":
    if sys.flags.optimize:
        raise RuntimeError("assertions required")
    if sys.argv[1:] == ["report"]:
        report()
        sys.exit()
    current = os.getenv("BIN", "bcache")
    order = random.Random(int(os.getenv("SEED", 175)))
    for gap in map(int, os.getenv("GAPS", "0 1000").split()):
        n = 4096 if gap == 0 else 224
        for r in range(int(os.getenv("BLOCKS", 8))):
            ids = random.Random(200 + r).choices(range(256), k=n)
            sets = b"".join(
                frame(b"SET", key(i), val(j + 100000)) for j, i in enumerate(ids)
            )
            gets = b"".join(frame(b"GET", key(i)) for i in ids)
            want = b"".join(bulk(val(j + 100000)) for j in range(n))
            for mode in order.sample(["queue", "direct", "park"], 3):
                os.environ["SPIN"] = "-2" if mode == "queue" else "0"
                direct = mode == "direct"
                os.environ["BIN"] = current if direct else os.getenv("PRIOR", current)
                with mapped(direct) as (a, b):
                    load(b.socket)
                    lib.enable(2 if direct else 1)
                    ts = (ct.c_uint64 * (2 * n))()
                    cpu = usage(a)[0]
                    start = time.monotonic_ns()
                    with burst(a, 1, 64):
                        until = time.monotonic() + 0.1
                        while not lib.sleeping():
                            assert time.monotonic() < until
                        hits = lib.set_trial(
                            direct,
                            n,
                            gap,
                            sets,
                            len(sets) // n,
                            gets,
                            len(gets) // n,
                            want,
                            len(want) // n,
                            ts,
                        )
                        assert hits >= 0, hits
                    elapsed = time.monotonic_ns() - start
                    cpu = usage(a)[0] - cpu
                    last = {i: val(j + 100000) for j, i in enumerate(ids)}
                    exchange(
                        b,
                        b"".join(frame(b"GET", key(i)) for i in last),
                        b"".join(bulk(v) for v in last.values()),
                    )
                    print(
                        json.dumps(
                            [
                                gap,
                                r,
                                mode,
                                hits,
                                lib.wake_count(),
                                elapsed,
                                cpu,
                                list(ts),
                            ]
                        ),
                        flush=True,
                    )
