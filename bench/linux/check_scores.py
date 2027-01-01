"""Linux only. Run unprivileged with disposable servers and procfs.
Only the servers change their own score. The caller never writes procfs.
"""
import os
from pathlib import Path
import shutil
import time

from harness import server

if not __debug__ or os.geteuid() == 0:
    raise RuntimeError("run as an unprivileged user with assertions enabled")


def score(pid):
    return int(Path(f"/proc/{pid}/oom_score_adj").read_text())


def expect_score(pid, expected):
    for _ in range(200):
        if score(pid) == expected:
            return
        time.sleep(.005)
    raise AssertionError((pid, score(pid), expected))


def child_score(a, target):
    for i in range(100):
        assert a(f"SET k{i} v") == b"+OK"
    assert a("CONFIG SET rdb-key-save-delay 5000") == b"+OK"
    assert a("BGSAVE") == b"+Background saving started"
    children = Path(f"/proc/{a.pid}/task/{a.pid}/children")
    for _ in range(100):
        pids = children.read_text().split()
        if pids:
            assert len(pids) == 1
            expect_score(int(pids[0]), target)
            break
        time.sleep(.002)
    else:
        raise AssertionError("missing background save")
    for _ in range(500):
        if b"rdb_bgsave_in_progress:0" in a("INFO persistence"):
            assert b"rdb_last_bgsave_status:ok" in a("INFO persistence")
            return
        time.sleep(.01)
    raise AssertionError("save did not complete")


def check(binary):
    base = score(os.getpid())
    assert 0 <= base < 750
    with server(binary) as (a, _):
        expect_score(a.pid, base)
        assert a(("CONFIG", "SET", "oom-score-adj-values", "17 42 201")) == b"+OK"
        expect_score(a.pid, base)
        assert a("CONFIG SET oom-score-adj relative") == b"+OK"
        assert a("CONFIG GET oom-score-adj")[1] == b"yes"
        expect_score(a.pid, base+17)
        assert a("REPLICAOF 127.0.0.1 1") == b"+OK"
        expect_score(a.pid, base+42)
        assert a("REPLICAOF NO ONE") == b"+OK"
        expect_score(a.pid, base+17)
        child_score(a, base+201)
        expect_score(a.pid, base+17)
        assert a(("CONFIG", "SET", "oom-score-adj", "absolute",
                  "oom-score-adj-values", "99 199 299")) == b"+OK"
        expect_score(a.pid, 99)
        assert a(("CONFIG", "SET", "oom-score-adj-values", "91 92 93",
                  "maxmemory-policy", "invalid")).startswith(b"-ERR")
        expect_score(a.pid, 99)
        assert a("CONFIG GET oom-score-adj-values")[1] == b"99 199 299"
        # One request fails in the kernel after earlier settings were staged.
        # Use an unprivileged process with no CAP_SYS_RESOURCE.
        old_hz = a("CONFIG GET hz")
        denied = a(("CONFIG", "SET", "hz", "70", "oom-score-adj-values", "-1 1 20"))
        assert denied.startswith(b"-ERR") and b"oom_score_adj" in denied, denied
        assert a("CONFIG GET hz") == old_hz
        expect_score(a.pid, 99)
        assert a("CONFIG GET oom-score-adj-values")[1] == b"99 199 299"
        # A later TLS error must also leave the original process score in force.
        assert a(("CONFIG", "SET", "oom-score-adj-values", "17 18 19",
                  "tls-cert-file", "missing", "tls-port", "23456")).startswith(b"-ERR")
        expect_score(a.pid, 99)
        assert a("CONFIG GET oom-score-adj-values")[1] == b"99 199 299"
        assert a(("CONFIG", "SET", "oom-score-adj-values", "1500 1600 1700")) == b"+OK"
        expect_score(a.pid, 1000)
        assert a("CONFIG SET oom-score-adj no") == b"+OK"
        expect_score(a.pid, base)
    with server(binary, extra=["--oom-score-adj", "absolute",
                               "--oom-score-adj-values", "34", "56", "78"]) as (a, _):
        expect_score(a.pid, 34)
        assert a("CONFIG SET oom-score-adj no") == b"+OK"
        expect_score(a.pid, base)
    assert score(os.getpid()) == base
    print(binary, "scores verified, inherited", base, flush=True)


if __name__ == "__main__":
    check(shutil.which("redis-server"))
    check(os.environ["BCACHE"])
