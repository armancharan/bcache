from harness import *
import threading

with mapped() as (a, b), cf.ThreadPoolExecutor(8) as pool:
    lib.enable(1)
    load(b.socket)
    for spin in (0, -2):
        lib.config(a.socket.fileno(), spin)
        total = woken = 0
        for r in range(10):
            barrier = threading.Barrier(8, timeout=1)

            def worker(i):
                for j in range(50):
                    barrier.wait()
                    req = frame(b"SET", key(i), val(j + 1))
                    resp = ok
                    if j % 2:
                        req = frame(b"GET", key(i))
                        resp = bulk(val(j))
                    latency = (ct.c_uint64 * 1)()
                    rc = lib.shared(i, 1, 1, req, len(req), resp, len(resp), latency)
                    assert rc == 0, (
                        rc,
                        spin,
                        r,
                        i,
                        j,
                        lib.commands(),
                        lib.wake_count(),
                        lib.waits(),
                        lib.sleeping(),
                        time.monotonic() - started,
                    )

            started = time.monotonic()
            with burst(a, 8, 64):
                jobs = [pool.submit(worker, i) for i in range(8)]
                for job in jobs:
                    job.result()
            assert lib.commands() == 400
            assert lib.wake_count() > 0
            for i in range(8):
                assert b("GET key:%08d" % i) == val(49)
            total += lib.commands()
            woken += lib.wake_count()
        print("spin", spin, "requests", total, "wakes", woken, "matched")
