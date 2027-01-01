"""Instrumented first-touch races. The server must never wait for the writer."""
import os
import signal

from lifetime import enable
from lifetime_set import data, grant, put, read, lib, session, value

for hint in (0, 1):
    for phase in (1, 2):
        for kill in (False, True):
            with session() as (a, b, ids, _):
                assert b("SET key:00000000 original") == b"+OK"
                assert read(ids[0]) == b"original"
                grant(a, hint)
                child = os.fork()
                if not child:
                    lib.stop_before_commit(phase)
                    os._exit(0 if put(hint, ids[0], value(1)) == 0 else 1)
                try:
                    assert os.WIFSTOPPED(os.waitpid(child, os.WUNTRACED)[1])
                    assert b("GET key:00000000") == b"original"
                    assert b("FLUSHDB") == b"+OK"
                    assert b("SET key:00000000 original") == b"+OK"
                    # FLUSHDB invalidates the mirror. Explicitly refill it
                    # to recreate the same bytes before the new grant.
                    enable(a)
                    assert b("GET key:00000000") == b"original"
                    assert read(ids[0]) == b"original"
                    grant(a, hint)
                finally:
                    os.kill(child, signal.SIGKILL if kill else signal.SIGCONT)
                    status = os.waitpid(child, 0)[1]
                assert status == (signal.SIGKILL if kill else 0)
                assert read(ids[0]) == b"original"
                assert put(hint, ids[255], value(2)) == 1
                assert b("GET key:00000255") == data(2)
                assert b("GET key:00000000") == b"original"
print("first-touch suspension, death and identical-value regrant passed")
