"""Check every read while timing a changing working set, including fallback."""

from values import *

if sys.flags.optimize:
    raise RuntimeError("requires assertions")
os.environ["SPIN"] = "0"
names = [key(i) for i in range(256)]
buf = ct.create_string_buffer(4096)
for r in (
    range(6) if "SEED_INDEX" not in os.environ else [int(os.environ["SEED_INDEX"])]
):
    for label in ("mixed", "full", "hot", "dense"):
        rng = random.Random(311 + r)
        values = dataset("mixed" if label in ("mixed", "dense") else "512", rng)
        if label == "dense":
            values = [v + bytes(256) for v in values]
        lengths = list(map(len, values))
        reads = misses = 0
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
                exchange(b, frame(b"SET", names[0], b"finished"), ok)
                assert (
                    lib.registered_bytes(ids[0], buf, len(buf)) == 8
                    and buf[:8] == b"finished"
                )
                print(
                    label,
                    r,
                    reads,
                    misses,
                    round(elapsed / len(trace)),
                    round(st.median(writes)),
                    sorted(writes)[int(0.99 * len(writes))],
                    peak,
                    flush=True,
                )
