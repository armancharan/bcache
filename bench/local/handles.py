"""Mean ns per synchronous iteration. Include queue fallbacks and check readback."""

from harness import *
from collections import defaultdict
import math

word = ct.c_uint64
lib.register_name.restype = word
lib.registered_read.argtypes = [word, ct.POINTER(word)]
lib.registered_write.argtypes = [word, word]
lib.ready8.argtypes = [word]


def register(k):
    return lib.register_name(k, len(k))


def bind(names):
    if os.getenv("INDIVIDUAL"):
        return [register(k) for k in names]
    width = len(names[0])
    assert all(len(k) == width for k in names)
    ids = (word * len(names))()
    assert lib.register_batch(b"".join(names), len(names), width, ids) == 0
    return ids


def ready(handle):
    end = time.monotonic() + 0.15
    while not (lib.ready8(handle) if handle else lib.grant_open()):
        if time.monotonic() > end:
            raise TimeoutError("no grant")


def mixed():
    # Continuous TCP GETs compete with one native producer. Keep the key
    # sequence deterministic so the observer can reject reordered values.
    current = os.getenv("BIN", "bcache")
    n = 65536
    os.environ.update(SPIN="0", BANK_MARK="128", BANK_WAIT="100000")
    order = random.Random(825)
    names = [key(i) for i in range(256)]
    values = [val(j + 100000) for j in range(n)]
    words = (word * n)(*(int.from_bytes(v, "little") for v in values))
    sets = b"".join(frame(b"SET", names[j % 256], v) for j, v in enumerate(values))
    results = {"banks": ([], [], []), "handles": ([], [], [])}
    for _ in range(8):
        for mode in order.sample(list(results), 2):
            cells = mode == "handles"
            os.environ["BIN"] = current if cells else os.getenv("PRIOR", current)
            with (
                mapped("cells" if cells else True) as (a, b),
                cf.ThreadPoolExecutor(1) as pool,
            ):
                load(b.socket)
                lib.enable(3 if cells else 2)
                handles = bind(names) if cells else []
                ids = (
                    (word * n)(*(handles[j % 256] for j in range(n))) if cells else None
                )
                elapsed = word()
                last = 0
                rate, lat, miss = results[mode]
                with burst(a, 1, 64):
                    ready(handles[-1] if cells else 0)
                    start = time.monotonic_ns()
                    job = pool.submit(
                        lib.handle_trial,
                        1,
                        n,
                        ids,
                        words,
                        sets,
                        len(sets) // n,
                        b"",
                        0,
                        ct.byref(elapsed),
                    )
                    while not job.done():
                        t = time.monotonic_ns()
                        seen = int(b("GET key:00000000"), 16)
                        lat.append(time.monotonic_ns() - t)
                        assert last <= seen < n + 100000 and (
                            seen == 0 or (seen >= 100000 and (seen - 100000) % 256 == 0)
                        )
                        last = seen
                    falls = job.result()
                    assert falls >= 0
                    miss.append(falls)
                rate.append(n * 1e9 / (time.monotonic_ns() - start))
                exchange(
                    b,
                    b"".join(frame(b"GET", k) for k in names),
                    b"".join(bulk(v) for v in values[-256:]),
                )
    for m, (rate, lat, miss) in results.items():
        print(
            m,
            "SET/s",
            round(st.median(rate)),
            "fallbacks",
            st.median(miss),
            "TCP reads",
            len(lat),
            "p50/p99 us",
            st.median(lat) / 1000,
            sorted(lat)[math.ceil(len(lat) * 0.99) - 1] / 1000,
        )


def report():
    rows = defaultdict(list)
    for line in sys.stdin:
        work, keys, r, mode, n, reg, run, total, cpu, falls, wakes = json.loads(line)
        rows[work, keys, mode].append(
            [reg / 1000, run / n, total / n, (reg + total) / n, cpu / n, falls, wakes]
        )
    print(
        "work keys mode registration_us loop_ns/op session_ns/op with_reg_ns/op server_ns/op fallbacks wakes"
    )
    for flags, data in sorted(rows.items()):
        print(*flags, *(round(st.median(col), 2) for col in zip(*data)))


def bench():
    os.environ.update(BANK_MARK="128", BANK_WAIT="100000")
    current = os.getenv("BIN", "bcache")
    n = int(os.getenv("COUNT", 65536))
    order = random.Random(int(os.getenv("SEED", 376)))
    for keys in map(int, os.getenv("KEYS_N", "256").split()):
        for work in os.getenv("WORK", "get cold set pair").split():
            job = {"get": 0, "cold": 0, "set": 1, "pair": 2}[work]
            os.environ["SPIN"] = os.getenv("READ_SPIN", "-2") if not job else "0"
            for r in range(int(os.getenv("BLOCKS", 8))):
                indices = random.Random(600 + r).choices(range(keys), k=n)
                values = [val(j + 100000 if job else i) for j, i in enumerate(indices)]
                words = (word * n)(*(int.from_bytes(v, "little") for v in values))
                names = [key(i) for i in range(keys)]
                sets = b"".join(
                    frame(b"SET", names[i], v) for i, v in zip(indices, values)
                )
                gets = b"".join(frame(b"GET", names[i]) for i in indices)
                for mode in order.sample(["handles", "banks"], 2):
                    cells = mode == "handles"
                    os.environ["BIN"] = (
                        current if cells else os.getenv("PRIOR", current)
                    )
                    with mapped("cells" if cells else True) as (a, b):
                        load(b.socket)
                        lib.enable(3 if cells else 2)
                        start = time.monotonic_ns()
                        handles = bind(names) if cells else []
                        reg = time.monotonic_ns() - start if cells else 0
                        if cells:
                            assert all(handles)
                        ids = (
                            (word * n)(*(handles[i] for i in indices))
                            if cells
                            else None
                        )
                        elapsed = word()
                        cpu = usage(a)[0]
                        start = time.monotonic_ns()
                        with burst(a, 1, 64):
                            ready(handles[-1] if cells else 0)
                            if work == "get":
                                buf = ct.create_string_buffer(120)
                                for i, k in enumerate(names):
                                    p = frame(b"GET", k)
                                    length = lib.one(p, len(p), buf)
                                    assert buf.raw[:length] == bulk(val(i))
                            falls = lib.handle_trial(
                                job,
                                n,
                                ids,
                                words,
                                sets,
                                len(sets) // n,
                                gets,
                                len(gets) // n,
                                ct.byref(elapsed),
                            )
                            assert falls >= 0, (work, mode, falls)
                        total = time.monotonic_ns() - start
                        cpu = usage(a)[0] - cpu
                        last = dict(zip(indices, values))
                        exchange(
                            b,
                            b"".join(frame(b"GET", names[i]) for i in last),
                            b"".join(bulk(v) for v in last.values()),
                        )
                        print(
                            json.dumps(
                                [
                                    work,
                                    keys,
                                    r,
                                    mode,
                                    n,
                                    reg,
                                    elapsed.value,
                                    total,
                                    cpu,
                                    falls,
                                    lib.wake_count(),
                                ]
                            ),
                            flush=True,
                        )


if __name__ == "__main__":
    if sys.flags.optimize:
        raise RuntimeError("requires assertions")
    if sys.argv[1:] == ["report"]:
        report()
    elif sys.argv[1:] == ["mixed"]:
        mixed()
    else:
        bench()
