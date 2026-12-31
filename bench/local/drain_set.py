"""Cost borne by the next TCP reader of a shared-memory write."""

from harness import *

os.environ["SPIN"] = "0"
order = random.Random(625)
results = {0: [], 1: [], 64: [], 128: []}
with mapped(True) as (a, b):
    load(b.socket)
    lib.enable(2)
    for r in range(256):
        for n in order.sample(list(results), len(results)):
            stamp = val(200000 + r * 256 + n)
            frames = [frame(b"SET", key(i), stamp) for i in range(n)]
            k = key(max(0, n - 1))
            if not n:
                exchange(b, frame(b"SET", k, stamp), ok)
            req = frame(b"GET", k)
            expected = bulk(stamp)
            with burst(a, 1, 64):
                end = time.monotonic() + 0.1
                while not lib.grant_open():
                    assert time.monotonic() < end
                for p in frames:
                    assert lib.direct_set(p, len(p))
                start = time.monotonic_ns()
                exchange(b, req, expected)
                results[n].append(time.monotonic_ns() - start)
for n, x in results.items():
    print(
        n, "pending, TCP GET median/p99 us", st.median(x) / 1000, sorted(x)[-3] / 1000
    )
