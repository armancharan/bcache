"""Check observable SET semantics across group boundaries on isolated loopback."""
import os
import re
import shutil
import socket

from harness import bulk, exchange, frame, key, ok, read, server, val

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

        # Cross both decimal header boundaries. Repeated keys must keep
        # the final binary value even across a storage shape change.
        for nk, nv in [(9, 8), (10, 9), (99, 1), (100, 10), (12, 0), (12, 8)]:
            keys = [b"\0\r\n" + bytes([i])*(nk-3) for i in range(23)]
            exchange(a, b"".join(frame(b"SET", k, b"_"*nv) for k in keys), ok*len(keys))
            writes = []
            final = {}
            for i in range(96):
                k = keys[i % len(keys)]
                value = bytes([i])*(nv + (i == 45))
                writes.append(frame(b"SET", k, value))
                final[k] = value
            exchange(a, b"".join(writes), ok*len(writes))
            exchange(b, b"".join(frame(b"GET", k) for k in keys),
                     b"".join(bulk(final[k]) for k in keys))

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
        # Keep the same offsets and delimiters but change the command.
        # A speculative hit must not authorize a write or lose later replies.
        frames = [frame(b"SET", key(i), val(i)) for i in range(32)]
        frames[19] = frame(b"XYZ", key(19), b"rejected")
        old = b("GET key:00000019")
        a.socket.sendall(b"".join(frames))
        with a.socket.makefile("rb") as stream:
            for i in range(32):
                response = read(stream)
                if i == 19:
                    assert response.startswith(b"-ERR unknown command"), response
                else:
                    assert response == b"+OK"
        assert b("GET key:00000019") == old and b("GET key:00000020") == val(20)
        # No LFU accesses or expiry changes may be collapsed.
        assert a("CONFIG SET maxmemory-policy allkeys-lfu") == b"+OK"
        assert a("CONFIG SET lfu-log-factor 0") == b"+OK"
        assert a("SET counter 00000000") == b"+OK"
        freq = int(a("OBJECT FREQ counter")[1:])
        exchange(a, frame(b"SET", b"counter", b"11111111")*64, ok*64)
        assert int(a("OBJECT FREQ counter")[1:]) >= freq + 64
        assert a("CONFIG SET maxmemory-policy noeviction") == b"+OK"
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
        # Rebuild the histogram from an empty state, then toggle it off
        # and on. Slow log entries use each frame's own binary arguments.
        expected = [[b"SET", key(500+i), bytes([i, 0, 13, 10])*2] for i in range(96)]
        payload = b"".join(frame(*args) for args in expected)
        for tracking in ("yes", "no", "yes"):
            assert a("CONFIG SET slowlog-log-slower-than 1") == b"+OK"
            assert a(f"CONFIG SET latency-tracking {tracking}") == b"+OK"
            assert a("CONFIG RESETSTAT") == b"+OK"
            assert a("SLOWLOG RESET") == b"+OK"
            exchange(a, payload, ok*96)
            assert b"cmdstat_set:calls=96," in b("INFO commandstats")
            histogram = b("LATENCY HISTOGRAM SET")
            if tracking == "yes":
                assert histogram[1][1] == histogram[1][3][-1] == b":96", histogram
            else:
                assert histogram == [], histogram
            logged = [entry[3] for entry in b("SLOWLOG GET 128") if entry[3][0] == b"SET"]
            indexes = [expected.index(args) for args in logged]
            assert indexes == sorted(set(indexes), reverse=True)
            exchange(b, b"".join(frame(b"GET", k) for _, k, _ in expected),
                     b"".join(bulk(v) for _, _, v in expected))
        # A zero threshold must include even commands shorter than 1 µs.
        # Leave space for CONFIG and SLOWLOG commands in the 128-entry log.
        assert a("CONFIG SET slowlog-log-slower-than 0") == b"+OK"
        for suffix in ([], [b"EX", b"3600"]):
            requests = [args + suffix for args in expected]
            wire = b"".join(frame(*args) for args in requests)
            exchange(a, wire, ok*96)
            assert a("SLOWLOG RESET") == b"+OK"
            exchange(a, wire, ok*96)
            entries = a("SLOWLOG GET 128")
            assert [e[3] for e in entries if e[3][0] == b"SET"] == requests[::-1]
        print("pipeline SET checks passed", binary, total, flush=True)


for path in [shutil.which("redis-server"), "./base", os.getenv("BIN", "./bcache")]:
    check(path)
