"""One producer. Optionally GET after each SET. Always check final state via TCP."""

from harness import *
import math


def client_cpu():
    data = (ct.c_uint64 * 3)()
    assert lib.usage(os.getpid(), data) == 0
    return data[0]


def report():
    groups = {}
    for line in sys.stdin:
        gap, r, mode, hits, wakes, elapsed, cpu, ts, *cost = json.loads(line)
        a, b, h, c, rate, w, client = groups.setdefault(
            (gap, mode), ([], [], [], [], [], [], [])
        )
        n = len(ts) // 2
        a.extend(ts[::2])
        b.extend(ts[1::2])
        h.append(hits / n)
        c.append(cpu / n)
        rate.append(n * 1e9 / elapsed)
        w.append(wakes)
        if cost:
            client.append(cost[0] / n)
    print(
        "gap mode SETmean/50/99/99.9 GET50/99/99.9 (ns) hit% server_ns/iteration iterations/s wakes client_ns/iteration"
    )
    for (gap, m), (a, b, h, c, rate, w, client) in sorted(groups.items()):
        a.sort()
        b.sort()
        print(
            gap,
            m,
            round(st.mean(a)),
            *(a[math.ceil(len(a) * p) - 1] for p in (0.5, 0.99, 0.999)),
            *(b[math.ceil(len(b) * p) - 1] for p in (0.5, 0.99, 0.999)),
            round(st.mean(h) * 100, 2),
            round(st.median(c)),
            round(st.median(rate)),
            st.median(w),
            round(st.median(client)) if client else "-",
        )


if __name__ == "__main__":
    if sys.flags.optimize:
        raise RuntimeError("assertions required")
    if sys.argv[1:] == ["report"]:
        report()
        sys.exit()
    modes = os.getenv("MODES", "queue direct park").split()
    current = os.getenv("BIN", "bcache")
    order = random.Random(int(os.getenv("SEED", 175)))
    for gap in map(int, os.getenv("GAPS", "0 1000").split()):
        n = int(os.getenv("COUNT", 4096)) if gap == 0 else 224
        for r in range(int(os.getenv("BLOCKS", 8))):
            ids = random.Random(200 + r).choices(range(256), k=n)
            sets = b"".join(
                frame(b"SET", key(i), val(j + 100000)) for j, i in enumerate(ids)
            )
            gets = b"".join(frame(b"GET", key(i)) for i in ids)
            want = b"".join(bulk(val(j + 100000)) for j in range(n))
            for mode in order.sample(modes, len(modes)):
                if mode not in ("direct", "queue", "park") and not mode.startswith(
                    "bank"
                ):
                    raise ValueError(mode)
                os.environ["SPIN"] = "-2" if mode == "queue" else "0"
                os.environ.pop("BANK_MARK", None)
                if mode.startswith("bank"):
                    mark, wait = mode[4:].split("+")
                    os.environ["BANK_MARK"] = mark
                    os.environ["BANK_WAIT"] = wait
                direct = mode == "direct" or mode.startswith("bank")
                if mode == "direct":
                    os.environ["BIN"] = os.getenv("SINGLE", current)
                else:
                    os.environ["BIN"] = (
                        current if direct else os.getenv("PRIOR", current)
                    )
                with mapped(direct) as (a, b):
                    load(b.socket)
                    lib.enable(2 if direct else 1)
                    ts = (ct.c_uint64 * (2 * n))()
                    client = client_cpu()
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
                            0 if os.getenv("SET_ONLY") else len(gets) // n,
                            want,
                            len(want) // n,
                            ts,
                        )
                        assert hits >= 0, hits
                    elapsed = time.monotonic_ns() - start
                    cpu = usage(a)[0] - cpu
                    client = client_cpu() - client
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
                                client,
                            ]
                        ),
                        flush=True,
                    )
