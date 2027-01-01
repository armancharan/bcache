"""Exercise the standalone signal path, including reload from the same folder."""
import os
import signal
import tempfile
from pathlib import Path

from harness import server

if not __debug__:
    raise RuntimeError("assertions required")

binary = os.getenv("BIN", "./bcache")
for sig in (signal.SIGINT, signal.SIGTERM):
    for save in (True, False):
        with tempfile.TemporaryDirectory() as folder:
            options = ["--save", "3600 1", "--shutdown-on-" + sig.name.lower(),
                       "save now" if save else "nosave now"]
            with server(binary, folder, options) as (c, peer):
                assert c("SET before acknowledged") == b"+OK"
                assert peer("GET before") == b"acknowledged"
                os.kill(c.pid, sig)
                assert c.socket.recv(1) == b""
            assert Path(folder, "dump.rdb").exists() == save, (sig, save)
            with server(binary, folder) as (c, _):
                assert c("GET before") == (b"acknowledged" if save else b"$-1")
print("SIGINT and SIGTERM save and nosave restarts passed", binary)
