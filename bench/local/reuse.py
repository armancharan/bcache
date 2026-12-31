"""Check every read while timing a changing working set, including fallback."""

from values import *

if sys.flags.optimize:
    raise RuntimeError("requires assertions")
os.environ["SPIN"] = "0"
names = [key(i) for i in range(256)]
buf = ct.create_string_buffer(4096)


def workload(label, r):
    if label not in ("mixed", "dense", "full", "hot"):
        raise ValueError(label)
    rng = random.Random(311 + r)
    values = dataset("mixed" if label in ("mixed", "dense") else "512", rng)
    if label == "dense":
        values = [v + bytes(256) for v in values]
    lengths = list(map(len, values))
    # Prepare the trace outside the timer. Use exactly the same operations
    # on each server even when the number of fallback GETs differs.
    trace = []
    for _ in range(8192):
        i = rng.randrange(len(names))
        if rng.randrange(20) == 0:
            if label == "hot":
                i = 0
            v = rng.randbytes(rng.choice(lengths))
            trace.append((i, v, frame(b"SET", names[i], v)))
        else:
            trace.append((i, None, frame(b"GET", names[i])))
    return values, trace


def trial(label, r):
    values, trace = workload(label, r)
    reads = misses = 0
    lengths = list(map(len, values))
    aligned = [(n + 15) & ~15 for n in lengths]
    current = peak = sum(aligned)
    for i, v, _ in trace:
        if v is not None:
            size = (len(v) + 15) & ~15
            current += size - aligned[i]
            peak = max(peak, current)
            aligned[i] = size
    with mapped("pool") as (a, b):
        lib.enable(3)
        ids = bind(names)
        with burst(a, 1, 64):
            ready(ids[-1])
            for k, v in zip(names, values):
                exchange(b, frame(b"SET", k, v), ok)
            writes = []
            start = time.perf_counter_ns()
            for i, v, cmd in trace:
                if v is not None:
                    t = time.perf_counter_ns()
                    exchange(b, cmd, ok)
                    writes.append(time.perf_counter_ns() - t)
                    values[i] = v
                    continue
                reads += 1
                n = lib.registered_bytes(ids[i], buf, len(buf))
                if n < 0:
                    misses += 1
                    exchange(b, cmd, bulk(values[i]))
                else:
                    assert buf[:n] == values[i]
            elapsed = time.perf_counter_ns() - start
            # Check that the session is live without changing any value.
            # At least one value fits in every trace.
            assert any(lib.registered_bytes(h, buf, len(buf)) >= 0 for h in ids)
        # Verify the final server state independently, including the last
        # updates to keys that the random stream never read afterwards.
        b.socket.sendall(b"".join(frame(b"GET", k) for k in names))
        with b.socket.makefile("rb") as replies:
            for v in values:
                expected = bulk(v)
                assert replies.read(len(expected)) == expected
        return reads, misses, elapsed, writes, peak


def percentile(xs, p):
    return sorted(xs)[math.ceil(p * len(xs)) - 1]


def compare(baseline, candidate, blocks):
    # Keep the Python client and request trace fixed. Swap server launch
    # order every block. Both binaries must support the same pool ABI.
    for r in range(blocks):
        for label in ("mixed", "full", "hot", "dense"):
            pair = {}
            for build in [0, 1] if r % 2 == 0 else [1, 0]:
                os.environ["BIN"] = (baseline, candidate)[build]
                pair[build] = trial(label, r)
            assert pair[0][:2] == pair[1][:2] and pair[0][4] == pair[1][4]
            print(json.dumps([label, r, pair[0], pair[1]]), flush=True)


def report():
    groups = defaultdict(list)
    for line in sys.stdin:
        label, r, before, after = json.loads(line)
        groups[label].append((before, after))
    print(
        "trace version blocks reads misses SETs pooled_p50_us pooled_p99_us median_block_p99_us faster_blocks"
    )
    for label, pairs in groups.items():
        for build in (0, 1):
            rows = [pair[build] for pair in pairs]
            times = [t for row in rows for t in row[3]]
            tails = [percentile(row[3], 0.99) for row in rows]
            wins = sum(
                t < percentile(pair[1 - build][3], 0.99)
                for t, pair in zip(tails, pairs)
            )
            print(
                label,
                ("base", "candidate")[build],
                len(rows),
                sum(row[0] for row in rows),
                sum(row[1] for row in rows),
                len(times),
                *(
                    round(t / 1000, 3)
                    for t in (
                        percentile(times, 0.5),
                        percentile(times, 0.99),
                        st.median(tails),
                    )
                ),
                wins,
            )


if __name__ == "__main__":
    if sys.argv[1:] == ["report"]:
        report()
    elif len(sys.argv) == 4 and sys.argv[1] == "compare":
        compare(*sys.argv[2:], int(os.getenv("BLOCKS", 24)))
    elif len(sys.argv) == 3 and sys.argv[1] == "sizes":
        for r in range(6):
            values, trace = workload(sys.argv[2], r)
            print(-1, 0)
            for i, v in enumerate(values):
                print(i + 256, len(v))
            for i, v, _ in trace:
                if v is not None:
                    print(i, len(v))
    elif len(sys.argv) > 1:
        raise SystemExit("reuse.py [compare BASE CANDIDATE | report | sizes LABEL]")
    else:
        for r in (
            range(6)
            if "SEED_INDEX" not in os.environ
            else [int(os.environ["SEED_INDEX"])]
        ):
            for label in ("mixed", "full", "hot", "dense"):
                reads, misses, elapsed, writes, peak = trial(label, r)
                print(
                    label,
                    r,
                    reads,
                    misses,
                    round(elapsed / (reads + len(writes))),
                    round(st.median(writes)),
                    percentile(writes, 0.99),
                    peak,
                    flush=True,
                )
