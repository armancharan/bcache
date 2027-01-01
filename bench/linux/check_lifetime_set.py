"""Extra Linux lifecycle cases. Requires the instrumented client build."""
import os
import signal
import time

from lifetime_set import data, grant, lib, put, read, session, value

# Hold a producer just after its commit CAS, before it knows the outcome.
# SIGKILL the producer or the server, then check the surviving side.
for hint in (0, 1):
    with session() as (a, b, ids, _):
        h = ids[0]
        grant(a, True)
        assert put(1, h, value(1)) == 1
        assert b("GET key:00000000") == data(1)
        grant(a, False)
        assert put(0, h, value(1)) == 1
        # Same bytes and flags as before. Only the grant generation differs.
        assert put(1, h, value(2)) == 0
        assert read(h) == data(1)
        assert b("GET key:00000000") == data(1)
        grant(a, hint)
        os.kill(a.pid, signal.SIGSTOP)
        try:
            assert os.WIFSTOPPED(os.waitpid(a.pid, os.WUNTRACED)[1])
            time.sleep(0.60)
            assert put(hint, h, value(3)) == 1 and read(h) == data(3)
        finally:
            os.kill(a.pid, signal.SIGCONT)
        assert b("GET key:00000000") == data(3)

        for kill_server in (False, True):
            grant(a, hint)
            child = os.fork()
            if not child:
                lib.stop_after_commit()
                rc = put(hint, h, value(5 if kill_server else 4))
                os._exit(0 if rc == -1 else 1)
            try:
                assert os.WIFSTOPPED(os.waitpid(child, os.WUNTRACED)[1])
                assert read(h) == data(5 if kill_server else 4)
                if kill_server:
                    os.kill(a.pid, signal.SIGKILL)
                    os.waitid(os.P_PID, a.pid, os.WEXITED | os.WNOWAIT)
                    assert lib.lifetime_dead() and read(h) is None
                else:
                    # The server can drain without waiting for the producer.
                    assert b("GET key:00000000") == data(4)
            finally:
                os.kill(child, signal.SIGCONT if kill_server else signal.SIGKILL)
                status = os.waitpid(child, 0)[1]
            assert status == (0 if kill_server else signal.SIGKILL)
    print("generation, stopped server and post-CAS death passed", hint)


def observe(h, last, notify):
    assert read(h) == data(0)
    os.write(notify, b"1")
    previous = 0
    deadline = time.monotonic() + 5
    while previous < last:
        got = read(h)
        assert got is not None
        i = int.from_bytes(got[4:], "little")
        assert previous <= i <= last and got == data(i)
        if previous == 0 and i:
            os.write(notify, b"2")
        previous = i
        assert time.monotonic() < deadline


for hint in (0, 1):
    with session() as (a, b, ids, _):
        h = ids[0]
        grant(a, hint)
        assert put(hint, h, value(0)) == 1
        rd, wr = os.pipe()
        child = os.fork()
        if not child:
            os.close(rd)
            try:
                observe(h, 100000, wr)
            except BaseException:
                os._exit(1)
            os._exit(0)
        os.close(wr)
        try:
            assert os.read(rd, 1) == b"1"
            for i in range(1, 100001):
                assert put(hint, h, value(i)) == 1
                if i == 1:
                    assert os.read(rd, 1) == b"2"
        finally:
            os.close(rd)
            status = os.waitpid(child, 0)[1]
        assert status == 0
        assert b("GET key:00000000") == data(100000)
    print("100000 writes with an independent reader passed", hint)
