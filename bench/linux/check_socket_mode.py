"""Verify the Unix socket mode on disk, with the same umask for both servers."""
import os
from pathlib import Path
import shutil
import stat
import tempfile
from harness import server

if not __debug__:
    raise RuntimeError("assertions required")


def sample(binary, mode):
    with tempfile.TemporaryDirectory() as root:
        options = ["--unixsocket", "cache.sock", "--unixsocketperm", mode]
        with server(binary, root, options) as (client, _):
            path = Path(root) / "cache.sock"
            assert path.is_socket()
            return client("CONFIG GET unixsocketperm"), stat.S_IMODE(path.stat().st_mode)


original = os.umask(0o027)
try:
    for mode, bits in [("", 0o750), ("0", 0o750), ("600", 0o600), ("0770", 0o770)]:
        control = sample(os.getenv("REDIS_SERVER") or shutil.which("redis-server"), mode)
        result = sample(os.getenv("BIN", "./bcache"), mode)
        assert result == control and result[1] == bits, (mode, result, control)
finally:
    os.umask(original)
print("Unix socket reported and effective modes matched Redis")
