from harness import *

rng = random.Random(492)
with mapped() as (a, b):
    load(b.socket)
    for shape in ("quiet", "ping", "get", "write", "local"):
        for keys in (1, 256):
            total = commands = hits = 0
            for rep in range(4):
                lib.enable(1)
                with burst(a, 1, 64):
                    for j in range(16):
                        if shape == "ping":
                            assert b("PING") == b"+PONG"
                        if shape == "get":
                            assert b("GET key:00001000") == val(1000)
                        if shape == "write":
                            assert b("SET unrelated %s" % j) == b"+OK"
                        if shape == "local":
                            buf = ct.create_string_buffer(120)
                            wire = frame(b"SET", b"unrelated", val(j))
                            assert (
                                lib.one(wire, len(wire), buf) == 5 and buf.raw[:5] == ok
                            )
                        ids = rng.choices(range(keys), k=64)
                        req = b"".join(frame(b"GET", key(i)) for i in ids)
                        ans = b"".join(bulk(val(i)) for i in ids)
                        lat = (ct.c_uint64 * 64)()
                        got = lib.measure(
                            64, req, len(req) // 64, ans, len(ans) // 64, lat, 0
                        )
                        assert got >= 0
                        hits += got
                        total += 64
                commands += lib.commands()
            assert commands + hits == total + (64 if shape == "local" else 0)
            print(shape, keys, hits, total, round(100 * hits / total, 2))
