"""Check incremental Lua propagation over TCP, including replay after restart.

PYTHONPATH=bench/local BCACHE=./bcache REDIS_SERVER=$(which redis-server) \
    python3 bench/linux/lua_replication.py
"""

import os
import tempfile
import time
from contextlib import nullcontext

from harness import exchange, frame, read, server

if not __debug__:
    raise RuntimeError("requires assertions")

AOF = ["--appendonly", "yes", "--appendfsync", "always"]
OK = b"+OK"
NIL = b"$-1"
MIX = """
redis.call('set','shared','initial')
redis.set_repl(redis.REPL_AOF)
redis.call('set','shared','disk')
redis.call('set','disk',ARGV[1])
redis.set_repl(redis.REPL_REPLICA)
redis.call('set','shared','wire')
redis.call('set','wire','yes')
redis.set_repl(redis.REPL_NONE)
redis.call('set','shared','local')
redis.set_repl(redis.REPL_ALL)
return redis.call('set','common','yes')
"""
SLOW = """
redis.set_repl(redis.REPL_AOF)
redis.call('set','slow-a','yes')
local x = 0
for i=1,10000000 do x=x+i end
redis.set_repl(redis.REPL_REPLICA)
return redis.call('set','slow-r','yes')
"""
PAYLOAD = "a\0\xff\r\nb"


def barrier(a, b, key):
    assert a("SET " + key + " yes") == OK
    if b:
        for _ in range(200):
            if b("GET " + key) == b"yes":
                return
            time.sleep(.05)
        raise AssertionError(b("INFO replication"))


def write(a):
    # Both empty projections in a single round, surrounded by ordinary writes.
    commands = [frame(b"SET", b"head", b"yes")]
    for mode in ("AOF", "REPLICA", "NONE", "ALL"):
        body = f"redis.set_repl(redis.REPL_{mode});return redis.call('set',KEYS[1],'yes')"
        commands.append(frame(b"EVAL", body.encode(), b"1", mode.encode()))
    commands.append(frame(b"SET", b"tail", b"yes"))
    exchange(a, b"".join(commands), b"+OK\r\n" * len(commands))
    assert a(["EVAL", """
redis.set_repl(redis.REPL_AOF)
redis.call('set','dated','yes','PXAT',4102444800000)
redis.call('publish','events','disk')
redis.set_repl(redis.REPL_NONE)
redis.call('publish','events','private')
redis.set_repl(redis.REPL_REPLICA)
redis.call('hset','hash','field','value')
redis.call('publish','events','wire')
redis.set_repl(redis.REPL_ALL)
return redis.call('publish','events','done')
""", "0"]) == b":0"
    sha = a(["SCRIPT", "LOAD", MIX]).decode()
    assert a(["EVALSHA", sha, "0", PAYLOAD]) == OK
    assert a(["EVAL", "redis.set_repl(1); redis.call('set','partial','yes'); "
              "return redis.call('incr','partial')", "0"]).startswith(b"-")
    assert a(["EVAL", "return redis.call('set','reset','yes')", "0"]) == OK
    lib = "#!lua name=route\nredis.register_function('put',function(k,a) " \
          "redis.set_repl(redis.REPL_REPLICA); return redis.call('set','func','yes') end)"
    assert a(["FUNCTION", "LOAD", lib]) == b"route"
    assert a("FCALL put 0") == OK
    assert a("CONFIG SET lua-time-limit 1") == OK
    assert a("MULTI") == OK
    for command in ["SELECT 2", ["EVAL", SLOW, "0"], "SET after yes",
                    ["EVAL", MIX, "0", PAYLOAD], "SELECT 0", "SET end yes"]:
        assert a(command) == b"+QUEUED"
    assert a("EXEC") == [OK] * 6


def check(c, target):
    disk = target != "replica"
    wire = target != "restart"
    common = dict(shared={"primary": b"local", "replica": b"wire", "restart": b"disk"}[target],
                  disk=PAYLOAD.encode("latin1") if disk else NIL,
                  wire=b"yes" if wire else NIL, common=b"yes")
    for db in (0, 2):
        assert c(f"SELECT {db}") == OK
        expected = dict(common)
        if db == 0:
            for key in ("head", "tail", "ALL", "reset", "end", "last"):
                expected[key] = b"yes"
            assert c("PEXPIRETIME dated") == (b":4102444800000" if disk else b":-2")
            assert c("HGET hash field") == (b"value" if wire else NIL)
            expected.update(AOF=b"yes" if disk else NIL, REPLICA=b"yes" if wire else NIL,
                            NONE=b"yes" if disk and wire else NIL,
                            partial=b"yes" if disk else NIL, func=b"yes" if wire else NIL,
                            after=NIL)
        else:
            expected.update({"slow-a": b"yes" if disk else NIL,
                             "slow-r": b"yes" if wire else NIL, "after": b"yes", "end": NIL})
        for key, value in expected.items():
            got = c("GET " + key)
            assert got == value, (target, db, key, got, value)


def run(binary, log, replica):
    print(binary, "AOF", log, "replica", replica, flush=True)
    with tempfile.TemporaryDirectory() as folder:
        with server(binary, folder=folder, extra=AOF if log else []) as (a, _):
            follower = server(binary, extra=["--replicaof", "127.0.0.1", str(a.port)])
            with follower if replica else nullcontext((None, None)) as (b, sub):
                barrier(a, b, "first")
                if b:
                    assert sub("SUBSCRIBE events") == [b"subscribe", b"events", b":1"]
                write(a)
                barrier(a, b, "last")
                check(a, "primary")
                if b:
                    check(b, "replica")
                    with sub.socket.makefile("rb") as messages:
                        for event in (b"wire", b"done"):
                            assert read(messages) == [b"message", b"events", event]
                assert a("SELECT 0") == OK
                assert a(["EVAL", "redis.set_repl(1); return redis.call('set','final','yes')", "0"]) == OK
        if log:
            with server(binary, folder=folder, extra=AOF) as (a, _):
                assert a("GET final") == b"yes"
                check(a, "restart")


def retire_backlog(binary):
    # BC_SAVE normally uses one checksummed record instead of MULTI. Let the
    # last replica leave and the backlog retire between slices of one script.
    from unittest.mock import patch
    print(binary, "BC_SAVE backlog retirement", flush=True)
    script = """
redis.set_repl(redis.REPL_REPLICA)
redis.call('set','hidden','yes')
local t = redis.call('time')
repeat local now = redis.call('time') until tonumber(now[1])-tonumber(t[1]) > 3
redis.set_repl(redis.REPL_AOF)
return redis.call('set','shown','yes')
"""
    with tempfile.TemporaryDirectory() as folder:
        settings = {"BC_SAVE": os.path.join(folder, "log")}
        extra = ["--repl-backlog-ttl", "1", "--lua-time-limit", "1"]
        with patch.dict(os.environ, settings), server(binary, folder=folder, extra=extra) as (a, _):
            with patch.dict(os.environ):
                del os.environ["BC_SAVE"]
                with server(binary, extra=["--replicaof", "127.0.0.1", str(a.port)]) as (b, _):
                    barrier(a, b, "start")
            assert b"repl_backlog_active:1" in a("INFO replication")
            a.socket.settimeout(12)
            assert a(["EVAL", script, "0"]) == OK
            assert b"repl_backlog_active:0" in a("INFO replication")
        with patch.dict(os.environ, settings), server(binary, folder=folder) as (a, _):
            assert a("MGET hidden shown") == [NIL, b"yes"]


if __name__ == "__main__":
    for binary in (os.environ["REDIS_SERVER"], os.environ["BCACHE"]):
        for config in [(True, True), (True, False), (False, True)]:
            run(binary, *config)
    retire_backlog(os.environ["BCACHE"])
    print("Lua propagation OK")
