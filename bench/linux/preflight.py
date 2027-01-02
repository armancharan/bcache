"""Check common setup failures before the Linux comparison suite."""
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile


def require(condition, message):
    if not condition:
        raise ValueError(message)


def executable(name):
    path = shutil.which(name)
    require(path, f"cannot find executable {name}")
    require(os.path.isabs(path), f"use an absolute path for {name}")
    return Path(path)


def output(*args):
    return subprocess.check_output(args, stderr=subprocess.STDOUT, timeout=5, text=True)


def redis_pair():
    server = executable(os.environ.get("REDIS_SERVER") or "redis-server")
    cli = executable(str(server.with_name("redis-cli")))
    require("v=8.12.2 " in output(server, "--version"), f"expected Redis 8.12.2 at {server}")
    require("8.12.2" in output(cli, "--version").split(), f"expected redis-cli 8.12.2 at {cli}")


def port_policy():
    # The comparison expects CONFIG SET port 1 to be refused.
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", 1))
        except PermissionError:
            return
        raise ValueError("port 1 is bindable, use an unprivileged test container with "
                         "net.ipv4.ip_unprivileged_port_start=1024")


def descriptors():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        listing = output("lsof", "-nP", "-a", "-p", str(os.getpid()),
                         "-iTCP", "-sTCP:LISTEN", "-Fn")
        require(f"n127.0.0.1:{s.getsockname()[1]}" in listing.splitlines(),
                "lsof cannot identify the test listener")


def ipv6():
    with socket.socket(socket.AF_INET6) as s:
        s.bind(("::1", 0))
        s.listen()
        output("nc", "-6", "-z", "-w", "1", "::1", str(s.getsockname()[1]))


def local():
    with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as s:
        path = os.path.join(tmp, "s.sock")
        s.bind(path)
        s.listen()
        output("nc", "-z", "-w", "1", "-U", path)


if __name__ == "__main__":
    if sys.platform != "linux":
        sys.exit("Run inside the Linux test environment")
    checks = {
        "bcache": lambda: executable(os.environ.get("BCACHE") or "./bcache"),
        "Redis and CLI": redis_pair,
        "OpenSSL": lambda: executable(os.environ.get("OPENSSL") or "openssl"),
        "privileged ports": port_policy,
        "descriptor visibility": descriptors,
        "IPv6 loopback and nc": ipv6,
        "Unix socket and nc": local,
    }
    failed = False
    for label, check in checks.items():
        try:
            check()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"{label} failed — {error}", file=sys.stderr)
            failed = True
    if failed:
        sys.exit(1)
    print("Linux prerequisites checked. The server tests still need to run.")
