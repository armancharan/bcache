"""Random warm reads. Time full copies and check each result after timing."""

from handles import *

lib.registered_bytes.argtypes = [word, ct.c_void_p, ct.c_uint]
lib.registered_set_bytes.argtypes = [word, ct.c_void_p, ct.c_uint]


def dataset(label, rng):
    if label == "mixed":
        sizes = [
            17,
            31,
            40,
            55,
            63,
            70,
            93,
            119,
            126,
            143,
            167,
            225,
            255,
            384,
            643,
            1011,
        ] * 16
        rng.shuffle(sizes)
    else:
        size = int(label)
        sizes = [size] * min(256, 131072 // max(1, (size + 15) // 16 * 16))
    return [rng.randbytes(n) for n in sizes]


def run(pending=False):
    os.environ["SPIN"] = "0"
    order = random.Random(391)
    samples = int(os.getenv("COUNT", 32768))
    labels = os.getenv("SIZES", "8 16 32 64 128 256 512 1024 2048 4096 mixed").split()
    for r in range(int(os.getenv("BLOCKS", 6))):
        for label in order.sample(labels, len(labels)):
            rng = random.Random(191 + r)
            values = dataset(label, rng)
            names = [key(i) for i in range(len(values))]
            sizes = (ct.c_uint * len(values))(*map(len, values))
            stride = (max(1, max(sizes)) + 63) & ~63
            expected = b"".join(v.ljust(stride, b"\0") for v in values)
            with mapped("writer" if pending else "pool") as (a, b):
                lib.enable(3)
                ids = bind(names)
                seq = (word * samples)(*rng.choices(ids, k=samples))
                with burst(a, 1, 64):
                    ready(ids[-1])
                    if pending:
                        for h, v in zip(ids, values):
                            assert lib.registered_set_bytes(h, v, len(v))
                    else:
                        for k, v in zip(names, values):
                            exchange(b, frame(b"SET", k, v), ok)
                    elapsed = word()
                    rc = lib.bytes_trial(
                        samples,
                        seq,
                        sizes,
                        expected,
                        stride,
                        ct.byref(elapsed),
                    )
                    assert rc == 0, (label, rc)
                    print(
                        json.dumps(
                            [
                                label,
                                r,
                                len(values),
                                sum(sizes),
                                elapsed.value / samples,
                            ]
                        ),
                        flush=True,
                    )


def pressure():
    import struct

    os.environ["SPIN"] = "0"
    n = 4096
    rows = defaultdict(list)
    for r in range(6):
        rng = random.Random(2026 + r)
        for size in rng.sample([128, 256, 512, 1024], 4):
            names = [key(i) for i in range(256)]
            values = [rng.randbytes(size) for _ in names]
            gets = b"".join(frame(b"GET", k) for k in names)
            expected = b"".join(bulk(v) for v in values)
            with mapped("pool") as (a, b):
                lib.enable(3)
                ids = bind(names)
                seq = (word * n)(*rng.choices(ids, k=n))
                b.socket.setblocking(True)
                b.socket.setsockopt(
                    socket.SOL_SOCKET, socket.SO_RCVTIMEO, struct.pack("ll", 2, 0)
                )
                with burst(a, 1, 64):
                    ready(ids[-1])
                    for k, v in zip(names, values):
                        exchange(b, frame(b"SET", k, v), ok)
                    elapsed = word()
                    misses = lib.pool_pressure(
                        b.socket.fileno(),
                        n,
                        seq,
                        gets,
                        len(gets) // 256,
                        expected,
                        len(expected) // 256,
                        size,
                        ct.byref(elapsed),
                    )
                    assert misses >= 0, (size, misses)
                    rows[size].append((100 * (1 - misses / n), elapsed.value / n))
    for size, x in sorted(rows.items()):
        print(
            size,
            "bytes, hit % and verified ns/read",
            *(round(st.median(c), 2) for c in zip(*x)),
        )


def churn():
    """Measure hit rate only. Python drives changing lengths and checks reads."""
    os.environ["SPIN"] = "0"
    names = [key(i) for i in range(256)]
    buf = ct.create_string_buffer(4096)
    for r in range(6):
        rng = random.Random(311 + r)
        values = dataset("mixed", rng)
        lengths = list(map(len, values))
        reads = misses = 0
        with mapped("pool") as (a, b):
            lib.enable(3)
            ids = bind(names)
            with burst(a, 1, 64):
                ready(ids[-1])
                for k, v in zip(names, values):
                    exchange(b, frame(b"SET", k, v), ok)
                for _ in range(32768):
                    i = rng.randrange(len(names))
                    if rng.randrange(20) == 0:
                        values[i] = rng.randbytes(rng.choice(lengths))
                        exchange(b, frame(b"SET", names[i], values[i]), ok)
                        continue
                    reads += 1
                    n = lib.registered_bytes(ids[i], buf, len(buf))
                    if n < 0:
                        misses += 1
                        exchange(b, frame(b"GET", names[i]), bulk(values[i]))
                    else:
                        assert buf[:n] == values[i]
                exchange(b, frame(b"SET", names[0], values[0]), ok)
                assert lib.registered_bytes(ids[0], buf, len(buf)) == len(values[0])
        print(reads, misses, round(100 * (1 - misses / reads), 3))


def summary():
    rows = defaultdict(list)
    for line in sys.stdin:
        label, r, n, size, ns = json.loads(line)
        rows[label, n, size].append(ns)
    print("bytes keys payload median_ns min max")
    for k, x in sorted(rows.items(), key=lambda p: p[0][2] / p[0][1]):
        print(*k, *(round(v, 2) for v in (st.median(x), min(x), max(x))))


if __name__ == "__main__":
    if sys.flags.optimize:
        raise RuntimeError
    if sys.argv[1:] == ["report"]:
        summary()
    elif sys.argv[1:] == ["pending"]:
        run(True)
    elif sys.argv[1:] == ["churn"]:
        churn()
    elif sys.argv[1:] == ["pressure"]:
        pressure()
    else:
        run()
