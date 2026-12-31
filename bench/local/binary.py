"""Paired SET acknowledgement, readback and drain costs for one local producer."""

from values import *
import struct

lib.renew_bytes.argtypes = [word]


class Op(ct.Structure):
    _fields_ = [("id", word), ("end", ct.c_uint), ("length", ct.c_uint)]


def workload(label, r, n):
    rng = random.Random(1021 + r)
    data = dataset("mixed" if label == "dense" else label, rng)
    if label == "dense":
        data = [v + bytes(256) for v in data]
    names = [key(i) for i in range(len(data))]
    lengths = list(map(len, data))
    trace = []
    for j in range(n):
        i = j if j < len(data) else rng.randrange(len(data))
        v = rng.randbytes(rng.choice(lengths))
        data[i] = v
        trace.append((i, frame(b"SET", names[i], v), len(v)))
    used = min(n, len(data))
    return names[:used], data[:used], trace


def trial(direct, names, data, trace):
    with mapped("writer") as (a, b):
        lib.enable(3)
        ids = bind(names)
        ops = (Op * len(trace))()
        frames = bytearray()
        for j, (i, cmd, length) in enumerate(trace):
            frames.extend(cmd)
            ops[j] = Op(ids[i], len(frames), length)
        frames = bytes(frames)
        b.socket.setblocking(True)
        for direction in (socket.SO_SNDTIMEO, socket.SO_RCVTIMEO):
            b.socket.setsockopt(socket.SOL_SOCKET, direction, struct.pack("ll", 2, 0))
        times = (word * len(trace))()
        retries = ct.c_uint()
        misses = ct.c_uint()
        probe = frame(b"GET", names[-1])
        expected = bulk(data[-1])
        with burst(a, 1, 64):
            ready(ids[-1])
            start = time.perf_counter_ns()
            falls = lib.binary_trial(
                b.socket.fileno(),
                direct,
                len(trace),
                ops,
                frames,
                times,
                ct.byref(retries),
                ct.byref(misses),
            )
            assert falls >= 0, falls
            t = time.perf_counter_ns()
            exchange(b, probe, expected)
            end = time.perf_counter_ns()
            wakes = lib.wake_count()
        closed = time.perf_counter_ns()
        b.socket.sendall(b"".join(frame(b"GET", k) for k in names))
        with b.socket.makefile("rb") as f:
            for v in data:
                want = bulk(v)
                assert f.read(len(want)) == want
    return [
        sum(times) / len(times),
        (closed - start) / len(times),
        end - t,
        wakes,
        retries.value,
        falls,
        misses.value,
        list(times),
    ]


def run():
    os.environ["SPIN"] = "0"
    rng = random.Random(237)
    labels = os.getenv("SIZES", "64 512 mixed dense 1024 4096").split()
    for r in range(int(os.getenv("BLOCKS", 12))):
        for label in rng.sample(labels, len(labels)):
            args = workload(label, r, int(os.getenv("COUNT", 2048)))
            for method in rng.sample([0, 1], 2):
                print(json.dumps([label, r, method, *trial(method, *args)]), flush=True)


def report():
    rows = defaultdict(list)
    for line in sys.stdin:
        label, r, direct, *stats = json.loads(line)
        rows[label, direct].append(stats)
    print(
        "size direct n mean_ns p50 p99 p999 pair_through_close_ns next_GET_us wakes retries tcp_set tcp_get"
    )
    for key_, blocks in sorted(rows.items()):
        mean, pair, drain, wakes, retries, falls, misses, samples = zip(*blocks)
        times = sorted(t for block in samples for t in block)
        print(
            *key_,
            len(times),
            round(st.median(mean), 2),
            *(times[math.ceil(p * len(times)) - 1] for p in (0.5, 0.99, 0.999)),
            round(st.median(pair), 2),
            round(st.median(drain) / 1000, 2),
            sum(wakes),
            sum(retries),
            sum(falls),
            sum(misses),
        )


def interleave():
    """One verified TCP observer after each group, including the final drain."""
    os.environ["SPIN"] = "0"
    rng = random.Random(739)
    rows = defaultdict(list)
    for r in range(12):
        names, values, trace = workload("512", r, 512)
        for gap in rng.sample([1, 16, 64], 3):
            for direct in rng.sample([0, 1], 2):
                with mapped("writer") as (a, b):
                    lib.enable(3)
                    ids = bind(names)
                    queries = [frame(b"GET", k) for k in names]
                    ops = [
                        (i, cmd, cmd[-n - 2 : -2], bulk(cmd[-n - 2 : -2]))
                        for i, cmd, n in trace
                    ]
                    falls = 0
                    with burst(a, 1, 64):
                        ready(ids[-1])
                        start = time.perf_counter_ns()
                        for j, (i, cmd, v, expected) in enumerate(ops, 1):
                            h = ids[i]
                            if not direct or not (
                                lib.registered_set_bytes(h, v, len(v))
                                or (
                                    lib.renew_bytes(h)
                                    and lib.registered_set_bytes(h, v, len(v))
                                )
                            ):
                                falls += 1
                                exchange(b, cmd, ok)
                            if j % gap == 0:
                                exchange(b, queries[i], expected)
                    elapsed = time.perf_counter_ns() - start
                    rows[gap, direct].append((elapsed / len(trace), falls))
                    b.socket.sendall(b"".join(queries))
                    with b.socket.makefile("rb") as f:
                        for v in values:
                            expected = bulk(v)
                            assert f.read(len(expected)) == expected
    print("SETs_per_TCP_GET direct ns_per_SET_including_observer TCP_SETs")
    for key_, blocks in sorted(rows.items()):
        ns, falls = zip(*blocks)
        print(*key_, round(st.median(ns)), sum(falls))


if __name__ == "__main__":
    if sys.flags.optimize:
        raise RuntimeError("requires assertions")
    if sys.argv[1:] == ["report"]:
        report()
    elif sys.argv[1:] == ["interleave"]:
        interleave()
    else:
        run()
