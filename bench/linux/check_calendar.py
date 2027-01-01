"""Deterministic wall-clock tests. Build only in a disposable source copy."""
from pathlib import Path
import subprocess
import tempfile
import time

from harness import server

if not __debug__:
    raise RuntimeError("assertions required")

# Only the test copy reads this file. Timer waits keep using CLOCK_MONOTONIC.
CLOCK = r"""
#include <stdio.h>
#include <time.h>
int test_calendar(int which, struct timespec *t) {
    if (which != CLOCK_REALTIME) return clock_gettime(which, t);
    FILE *f = fopen("calendar.ms", "r");
    if (!f) abort();
    unsigned long long ms;
    if (fscanf(f, "%llu", &ms) != 1) abort();
    fclose(f);
    t->tv_sec = ms / 1000;
    t->tv_nsec = (ms % 1000) * 1000000;
    return 0;
}
"""


def build(folder):
    root = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "archive", "HEAD"], cwd=root, stdout=archive, check=True)
        archive.seek(0)
        subprocess.run(["tar", "xf", "-"], cwd=folder, stdin=archive, check=True)
    for name in ("package.blood", "src/network/net.blood"):
        p = folder/name
        src = p.read_text()
        assert src.count('"clock_gettime"') == 1
        p.write_text(src.replace('"clock_gettime"', '"test_calendar"'))
    with (folder/"process.c").open("a") as out:
        out.write(CLOCK)
    subprocess.run(["blood", "check", "."], cwd=folder, check=True)
    subprocess.run(["blood", "--frozen", "build", "--release", "bcache.main",
                    "-o", "calendar-test"], cwd=folder, check=True)
    return folder/"calendar-test"


def set_time(folder, stamp):
    tmp = folder/"next.ms"
    tmp.write_text(str(stamp))
    tmp.replace(folder/"calendar.ms")


def check(binary, folder):
    start = 1800000000000
    due = start+90
    set_time(folder, start)
    with server(binary, folder) as (a, b):
        assert a("TIME") == [b"1800000000", b"0"]
        assert a(f"SET absolute bytes PXAT {due}") == b"+OK"
        assert a("SET relative content PX 90") == b"+OK"
        assert a("HSET h f v other keep") == b":2"
        assert a(f"HPEXPIREAT h {due} FIELDS 1 f") == [b":1"]
        assert a("SADD s member other") == b":2"
        assert a("SPEXPIRE s 90 MEMBERS 1 member") == [b":1"]
        assert a("SELECT 2") == b"+OK"
        assert a("SET in2 two PX 90") == b"+OK"
        assert b("WATCH absolute") == b"+OK"
        assert b("MULTI") == b"+OK"
        assert b("SET unseen wrong") == b"+QUEUED"
        assert a("SELECT 0") == b"+OK"
        for delta in (-3600000, -80, 0, 89, 90):
            set_time(folder, start+delta)
            for key in ("absolute", "relative"):
                assert a(f"PEXPIRETIME {key}") == b":%d" % due
                assert a(f"PTTL {key}") == b":%d" % (90-delta)
            assert a("MGET relative absent absolute relative") == [
                b"content", b"$-1", b"bytes", b"content"]
            assert a("HGET h f") == b"v"
            assert a("SISMEMBER s member") == b":1"
        set_time(folder, due+1)
        assert b("EXEC") == b"*-1"
        assert a("MGET relative absolute unseen") == [b"$-1"]*3
        assert a("HGET h f") == b"$-1" and a("HGET h other") == b"keep"
        assert a("SISMEMBER s member") == b":0" and a("SCARD s") == b":1"
        assert a("SELECT 2") == b"+OK" and a("GET in2") == b"$-1"
        assert a("SELECT 0") == b"+OK"
        assert a("SET persisted ok EX 3600") == b"+OK"
        assert a("SAVE") == b"+OK"
    set_time(folder, due+3600000)
    with server(binary, folder) as (a, _):
        assert a("PTTL persisted") == b":1"
        assert a("GET persisted") == b"ok"
        set_time(folder, due+3600002)
        assert a("GET persisted") == b"$-1"
        set_time(folder, due)
        assert a("GET persisted") == b"$-1"


def replay(binary, folder, preamble):
    # The base alone has expired at restart. The incremental log must
    # operate on it before checking the final deadlines.
    options = ["--appendonly", "yes", "--appendfsync", "always",
               "--aof-use-rdb-preamble", preamble]
    start = 1800000000000
    set_time(folder, start)
    with server(binary, folder, options) as (a, _):
        for name in ("lapsed", "renewed", "kept"):
            assert a(f"SET {name} old PX 100") == b"+OK"
        assert a("HSET h f old") == b":1"
        assert a("HPEXPIRE h 100 FIELDS 1 f") == [b":1"]
        assert a("BGREWRITEAOF").startswith(b"+")
        limit = time.monotonic()+10
        while time.monotonic() < limit:
            state = a("INFO persistence")
            if b"aof_rewrite_in_progress:0" in state and b"aof_rewrite_scheduled:0" in state:
                assert b"aof_last_bgrewrite_status:ok" in state
                break
            time.sleep(.01)
        else:
            raise TimeoutError("rewrite")
        assert a("PERSIST kept") == b":1"
        assert a("PEXPIRE renewed 200") == b":1"
        assert a("HPERSIST h FIELDS 1 f") == [b":1"]
    set_time(folder, start+101)
    with server(binary, folder, options) as (a, _):
        assert a("MGET lapsed renewed kept") == [b"$-1", b"old", b"old"]
        assert a("PTTL renewed") == b":99"
        assert a("PTTL kept") == b":-1"
        assert a("HGET h f") == b"old"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as src:
        binary = build(Path(src))
        with tempfile.TemporaryDirectory() as data:
            check(binary, Path(data))
        for mode in ("yes", "no"):
            with tempfile.TemporaryDirectory() as data:
                replay(binary, Path(data), mode)
        print("Clock changes, expiry boundaries, WATCH, snapshot and AOF replay passed")
