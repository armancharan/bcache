"""Kill a server with outstanding SETs. Never retry ambiguous writes."""
import os
import signal

from lifetime import frame, lib, names, read, session, val

if not __debug__:
    raise RuntimeError("requires assertions")

payload = b"".join(frame(b"SET", names[1], val(i)) for i in range(8192))
old = 0
for i in range(20):
    with session() as (a, b, ids, f):
        assert read(old) is None
        assert b("SET key:00000000 sentinel") == b"+OK"
        assert read(ids[0]) == b"sentinel"
        # Start a long pipeline on the other key. Leave most replies unread.
        b.socket.sendall(payload)
        want = b"+OK\r\n" * (1 << (i % 10))
        data = bytearray()
        while len(data) < len(want):
            chunk = b.socket.recv(len(want) - len(data))
            assert chunk
            data.extend(chunk)
        assert data == want
        os.kill(a.pid, signal.SIGKILL)
        status = os.waitid(os.P_PID, a.pid, os.WEXITED | os.WNOWAIT)
        assert status.si_code == os.CLD_KILLED and status.si_status == signal.SIGKILL
        assert lib.lifetime_dead()
        assert all(read(h) is None for h in ids)
        old = ids[0]
print("20 server deaths with outstanding TCP replies and fresh bindings passed")
