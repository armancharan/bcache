"""Check observable SET semantics across group boundaries on isolated loopback."""
import os
import re
import shutil
import socket

from harness import bulk, exchange, frame, key, ok, server, val

if not __debug__:
    raise RuntimeError("requires assertions")


def changes(client):
    info = client("INFO persistence")
    return int(re.search(rb"rdb_changes_since_last_save:(\d+)", info)[1])


def check(binary):
    with server(binary) as (a, b):
        a.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        for j in range(0, 8192, 256):
            exchange(a, b"".join(frame(b"SET", key(i), val(i)) for i in range(j, j+256)), ok*256)
        assert a("CONFIG RESETSTAT") == b"+OK"
        before = changes(b)
        total = 0
        state = {}
        for n in (31, 32, 33, 63, 64, 65, 1024, 4096):
            parts = []
            for j in range(n):
                k = key((j*71) % 173)
                state[k] = (j+total).to_bytes(8, "little")
                parts.append(frame(b"SET", k, state[k]))
            exchange(a, b"".join(parts), ok*n)
            total += n
        assert changes(b) == before+total
        assert b"cmdstat_set:calls=%d," % total in b("INFO commandstats")
        histogram = b("LATENCY HISTOGRAM SET")
        assert histogram[1][1] == b":%d" % total, histogram
        exchange(b, b"".join(frame(b"GET", k) for k in state), b"".join(map(bulk, state.values())))

        # Commands with the same wire length can still mean different things.
        # Exercise every switch point in the first group, plus the next group.
        for j in range(1, 34):
            group = [frame(b"SET", key(i), val(i+j)) for i in range(65)]
            expected = [ok]*65
            group[j] = frame(b"SET", key(0), b"x", b"NX")
            expected[j] = b"$-1\r\n"
            group[j+1] = frame(b"GET", key(0))
            expected[j+1] = bulk(val(j))
            group[j+2] = frame(b"SET", key(0), b"new\0data", b"PX", b"60000")
            group[j+3] = frame(b"SET", key(0), b"override", b"GET")
            expected[j+3] = bulk(b"new\0data")
            payload = b"".join(group)
            cut = (j+5)*len(group[0])-1
            a.socket.sendall(payload[:cut])
            exchange(a, payload[cut:], b"".join(expected))
            assert b("GET key:00000000") == b"override"
            assert b("PTTL key:00000000") == b":-1"

        # A same-size non-SET frame cannot be accepted on length alone.
        cmd = frame(b"SET", key(0), b"abcdefgh")
        other = frame(b"GET", b"q" * 26)
        assert len(cmd) == len(other)
        exchange(a, cmd*13 + other + cmd*18, ok*13+b"$-1\r\n"+ok*18)
        assert b("WATCH key:00000012") == b"+OK"
        commands = b"".join(frame(b"SET", key(i), val(i)) for i in range(64))
        exchange(a, commands, ok*64)
        exchange(b, frame(b"MULTI")+frame(b"GET", key(0))+frame(b"EXEC"),
                 ok+b"+QUEUED\r\n*-1\r\n")
        assert a("CONFIG SET slowlog-log-slower-than 0") == b"+OK"
        assert a("SLOWLOG RESET") == b"+OK"
        exchange(a, commands, ok*64)
        logged = a("SLOWLOG GET 100")
        assert [entry[3] for entry in logged if entry[3][0].upper() == b"SET"] == [
            [b"SET", key(i), val(i)] for i in reversed(range(64))]
        print("pipeline SET checks passed", binary, total, flush=True)


for path in [shutil.which("redis-server"), "./base", os.getenv("BIN", "./bcache")]:
    check(path)
