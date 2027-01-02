"""Inject writeback failures during Linux full sync with a dynamically linked build.

PYTHONPATH=bench/local BCACHE=./bcache REDIS_SERVER=$(which redis-server) \
    python3 bench/linux/writeback.py
"""

import errno
import os
import signal
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from full_sync import ID, NIL, follow, server, until

STUB = """
#define _GNU_SOURCE
#include <fcntl.h>
#include <unistd.h>
#include <stdlib.h>
#include <errno.h>
int sync_file_range(int fd, off64_t start, off64_t n, unsigned flags) {
    (void)fd;
    if (start != 0 || n <= 0 || flags != SYNC_FILE_RANGE_WRITE) abort();
    int proof = open("hint", O_CREAT | O_WRONLY, 0600);
    if (proof < 0) abort();
    close(proof);
    errno = atoi(getenv("FAIL_HINT"));
    return -1;
}
"""


def trial(stub, error):
    binary = os.environ["BCACHE"]
    fatal = error in (errno.EIO, errno.ENOSPC)
    value = b"z" * (1024 * 1024 + 32)
    rdb = (b"REDIS0011\xfe\x00\x00\x01x\x80" + len(value).to_bytes(4, "big")
           + value + b"\xff" + bytes(8))
    wire = b"+FULLRESYNC " + ID + b" 7\r\n$%d\r\n" % len(rdb) + rdb
    args = ["--appendonly", "yes", "--appendfsync", "everysec"]
    with tempfile.TemporaryDirectory() as folder:
        with patch.dict(os.environ, LD_PRELOAD=str(stub), FAIL_HINT=str(error)), \
                server(binary, folder=folder, extra=args) as (c, _):
            assert c("SET old intact") == b"+OK"
            with follow(c, wire, rejected=fatal):
                if fatal:
                    assert c("REPLICAOF NO ONE").startswith(b"-LOADING")
                    assert c("ROLE")[0] == b"slave"
                else:
                    until(lambda: b"master_link_status:up" in c("INFO replication"))
                    assert c("REPLICAOF NO ONE") == b"+OK"
                assert (Path(folder) / "hint").exists()
                os.kill(c.pid, signal.SIGKILL)
        for engine in (binary, os.environ["REDIS_SERVER"]):
            with server(engine, folder=folder, extra=args) as (c, _):
                assert c("GET old") == (b"intact" if fatal else NIL)
                assert c("GET x") == (NIL if fatal else value)
        print(errno.errorcode[error], "OK")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        so = Path(tmp) / "fault.so"
        subprocess.run([os.getenv("CC", "cc"), "-shared", "-fPIC", "-x", "c", "-", "-o", so],
                       input=STUB, text=True, check=True)
        for code in (errno.ENOSYS, errno.EPERM, errno.EIO, errno.ENOSPC):
            trial(so, code)
