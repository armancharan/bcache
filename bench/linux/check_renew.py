"""Check pipelined expiry refreshes against an independent expected state."""
import os
import re
import shutil
import time

from harness import bulk, exchange, frame, key, ok, server, val

if not __debug__:
    raise RuntimeError("assertions required")


def check(binary):
    with server(binary, extra=["--enable-debug-command", "yes"]) as (a, b):
        for start in range(0, 8192, 256):
            exchange(a, b"".join(frame(b"SET", key(i), val(i), b"EX", b"3600")
                                 for i in range(start, start+256)), ok*256)
        # Eight distinct keys per 32 writes. Repeated rows must contribute
        # once each to the sum of deadlines, even across fallback boundaries.
        for i in (2051, 2079):
            assert a(f"PERSIST {key(i).decode()}") == b":1"
        updates = [key(2048 + (j//32)*8 + j%8) for j in range(512)]
        exchange(a, b"".join(frame(b"SET", k, val(j), b"EX", b"7200")
                             for j, k in enumerate(updates)), ok*512)
        for k, j in {k: j for j, k in enumerate(updates)}.items():
            exchange(b, frame(b"GET", k), bulk(val(j)))
            assert 7190 < int(b(("TTL", k.decode()))[1:]) <= 7200
        info = b("INFO keyspace")
        match = re.search(rb"db0:keys=8192,expires=8192,avg_ttl=(\d+)", info)
        assert match, info
        if binary != shutil.which("redis-server"):
            # bcache reports the exact mean in ms. Redis uses sampling.
            mean = 3600000 + 3600000*128//8192
            assert mean-10000 <= int(match[1]) <= mean, info

        # Force lazy expiry inside a matching group. A blind overwrite
        # would return the right bytes but skip accounting for expiry.
        assert a("DEBUG SET-ACTIVE-EXPIRE 0") == b"+OK"
        assert a(f"DEL {key(4109).decode()}") == b":1"
        assert a("CONFIG RESETSTAT") == b"+OK"
        assert a(f"PEXPIRE {key(4103).decode()} 50") == b":1"
        time.sleep(0.15)
        assert b("DBSIZE") == b":8191"
        exchange(a, b"".join(frame(b"SET", key(i), val(i+1), b"EX", b"3600")
                             for i in range(4096, 4160)), ok*64)
        assert b"expired_keys:1\r\n" in b("INFO stats")
        assert b("DBSIZE") == b":8192"
        for i in range(4096, 4160):
            exchange(b, frame(b"GET", key(i)), bulk(val(i+1)))
            assert 3590 < int(b(("TTL", key(i).decode()))[1:]) <= 3600
        assert a("DEBUG SET-ACTIVE-EXPIRE 1") == b"+OK"

        # Hold the last frame back until another client confirms that
        # only complete commands ran. Two sendall calls alone may coalesce.
        for count in (7, 8, 15, 16, 17, 31, 32):
            start = 5000 + count*33
            last = key(start+count)
            complete = b"".join(frame(b"SET", key(start+j), val(j), b"EX", b"7200")
                                for j in range(count))
            partial = frame(b"SET", last, b"partial!", b"EX", b"7200")
            exchange(a, complete + partial[:-4], ok*count)
            exchange(b, frame(b"GET", key(start+count-1)), bulk(val(count-1)))
            exchange(b, frame(b"GET", last), bulk(val(start+count)))
            assert 3590 < int(b(("TTL", last.decode()))[1:]) <= 3600
            exchange(a, partial[-4:] + frame(b"GET", last), ok+bulk(b"partial!"))
            assert 7190 < int(b(("TTL", last.decode()))[1:]) <= 7200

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
        # Cross half-group boundaries, interleave repeated keys and ensure
        # that changing an equal-width deadline refreshes the right row.
        for count in (*range(7, 34), 63, 64, 65):
            frames = []
            state = {}
            for j in range(count):
                k = key(j % 13)
                seconds = 7200 if j == 15 else 3600
                state[k] = (val(count*100+j), seconds)
                frames.append(frame(b"SET", k, state[k][0], b"EX", str(seconds).encode()))
            exchange(a, b"".join(frames), ok*count)
            for k, (v, seconds) in state.items():
                exchange(b, frame(b"GET", k), bulk(v))
                assert seconds-10 < int(b(("TTL", k.decode()))[1:]) <= seconds

        # If slow commands are captured inside a group, the log must
        # contain the five arguments of that command in reverse order.
        assert a("CONFIG SET slowlog-log-slower-than 1") == b"+OK"
        assert a("SLOWLOG RESET") == b"+OK"
        expected_log = [[b"SET", key(i), val(i), b"PX", b"3600000"] for i in range(96)]
        exchange(a, payload, ok*96)
        logged = [entry[3] for entry in a("SLOWLOG GET 100") if entry[3][0] == b"SET"]
        indexes = [expected_log.index(args) for args in logged]
        assert indexes == sorted(set(indexes), reverse=True)
        assert a("CONFIG SET slowlog-log-slower-than 10000") == b"+OK"
        short = b"".join(frame(b"SET", key(i), val(i), b"PX", b"100") for i in range(96))
        exchange(a, short, ok*96)
        time.sleep(0.2)
        exchange(b, b"".join(frame(b"GET", key(i)) for i in range(96)), b"$-1\r\n"*96)
        exchange(b, frame(b"GET", key(96)), bulk(val(96)))
        print("renewals passed", binary, flush=True)


for path in (shutil.which("redis-server"), "./base", os.getenv("BIN", "./bcache")):
    check(path)
