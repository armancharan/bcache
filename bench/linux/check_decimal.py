"""Compare native decimal increments and persisted values over loopback TCP."""
import os
import shutil
from harness import server

if not __debug__:
    raise RuntimeError("assertions required")

with server(os.getenv("REDIS_SERVER") or shutil.which("redis-server")) as (redis, rr), \
     server(os.getenv("BIN", "./bcache")) as (cache, cr):
    count = 0
    for value in ("-0.1", "0.2", "1e-330", "1e400", "-1e400", "1e5000",
                  "1e-6000", "1.00000000000000001", "0x1p-2", "inf",
                  "nan", " 1", "1 ", "1\0", "", "1" * 5120, "-0"):
        for op, key, tail, read in (
                ("INCRBYFLOAT", "s", [], "GET s"),
                ("HINCRBYFLOAT", "h", ["f"], "HGET h f"),
                ("INCREX", "i", ["BYFLOAT"], "GET i")):
            cmd = [op, key, *tail, value]
            expected, actual = redis(cmd), cache(cmd)
            assert actual == expected, (op, value[:20], str(expected)[:90], str(actual)[:90])
            assert cr(read) == rr(read), (op, value[:20])
            count += 1
    for cmd in ("SET n 0.1 EX 300", "INCREX n BYFLOAT 0.2 UBOUND 0.25",
                "INCREX n BYFLOAT 0.2 UBOUND 0.25 SATURATE",
                "INCREX n BYFLOAT -1 LBOUND -0.1 SATURATE",
                "INCREX n BYFLOAT 1 LBOUND 2 UBOUND 1", "INCRBYFLOAT n 0.1"):
        assert cache(cmd) == redis(cmd), cmd
        assert cr("GET n") == rr("GET n"), cmd
        count += 1
    assert 0 < int(cr("TTL n")[1:]) <= 300
    print(count, "decimal operations and peer reads matched Redis")

    for value in ("1e400", "-1e400", "1e5000", "1e-400", "-0.0009", "inf", "-inf"):
        for cmd in ("LPUSH ready item", "BLPOP ready " + value, "DEL ready"):
            assert cache(cmd) == redis(cmd), cmd
    for length in (1, 5, 32, 40, 41, 42, 61):
        k = "k" * length
        for size in (0, 1, 9, 10, 35, 36, 37, 40, 41, 44, 45):
            for cmd in (["SET", k, "v" * size, "EX", "300"], ["OBJECT", "ENCODING", k]):
                assert cache(cmd) == redis(cmd), (length, size, cmd[0])
    print("timeout and encoding boundaries matched Redis")
