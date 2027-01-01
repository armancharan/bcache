"""Check pipelined expiry refreshes against an independent expected state."""
import os
import shutil
import time

from harness import bulk, exchange, frame, key, ok, server, val

if not __debug__:
    raise RuntimeError("assertions required")


def check(binary):
    with server(binary) as (a, b):
        for start in range(0, 8192, 256):
            exchange(a, b"".join(frame(b"SET", key(i), val(i), b"EX", b"3600")
                                 for i in range(start, start+256)), ok*256)
        # A same-width option change can mean seconds or milliseconds.
        # Check every switch point, including both sides of the group.
        for j in range(34):
            assert a("CONFIG RESETSTAT") == b"+OK"
            rows = [frame(b"SET", key(i), val(i+j), b"EX", b"3600") for i in range(96)]
            rows[j] = frame(b"SET", key(j), b"\0\r\nbytes", b"PX", b"9000")
            rows[j+1] = frame(b"SET", key(j+1), b"override", b"EX", b"7200")
            rows[j+2] = frame(b"SET", key(j+2), b"ignoreme", b"NX")
            rows[j+3] = frame(b"SET", key(j+3), b"persist!")
            expected = ok*(j+2) + b"$-1\r\n" + ok*(93-j)
            exchange(a, b"".join(rows), expected)
            assert b"cmdstat_set:calls=96," in b("INFO commandstats")
            assert b("LATENCY HISTOGRAM SET")[1][1] == b":96"
            assert 0 < int(b(f"PTTL {key(j).decode()}")[1:]) <= 9000
            assert 7100 < int(b(f"TTL {key(j+1).decode()}")[1:]) <= 7200
            assert b(f"PTTL {key(j+3).decode()}") == b":-1"
            exchange(b, frame(b"GET", key(j)), bulk(b"\0\r\nbytes"))
            exchange(b, frame(b"GET", key(j+1)), bulk(b"override"))
            exchange(b, frame(b"GET", key(j+3)), bulk(b"persist!"))
            exchange(b, frame(b"GET", key(95)), bulk(val(95+j)))

        payload = b"".join(frame(b"SET", key(i), val(i), b"PX", b"3600000") for i in range(96))
        for cut in (1, 32, 87, len(payload)-1):
            a.socket.sendall(payload[:cut])
            exchange(a, payload[cut:], ok*96)
        assert b("WATCH key:00000000") == b"+OK"
        exchange(a, payload, ok*96)
        exchange(b, frame(b"MULTI")+frame(b"GET", key(0))+frame(b"EXEC"),
                 ok+b"+QUEUED\r\n*-1\r\n")
        # An invalid deadline must produce an error and leave its value unchanged.
        invalid = frame(b"SET", key(32), b"badvalue", b"EX", b"0")
        first = len(payload)//96
        exchange(a, payload[:32*first]+invalid+payload[33*first:],
                 ok*32+b"-ERR invalid expire time in 'set' command\r\n"+ok*63)
        exchange(b, frame(b"GET", key(32)), bulk(val(32)))
        short = b"".join(frame(b"SET", key(i), val(i), b"PX", b"100") for i in range(96))
        exchange(a, short, ok*96)
        time.sleep(0.2)
        exchange(b, b"".join(frame(b"GET", key(i)) for i in range(96)), b"$-1\r\n"*96)
        exchange(b, frame(b"GET", key(96)), bulk(val(96)))
        print("renewals passed", binary, flush=True)


for path in (shutil.which("redis-server"), "./base", os.getenv("BIN", "./bcache")):
    check(path)
