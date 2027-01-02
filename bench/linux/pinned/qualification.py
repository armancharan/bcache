"""Recompute RC2 observations. A valid archive can describe a failed release gate."""
from pathlib import Path
import subprocess
import sys

from report import report

ROOT = Path(__file__).resolve().parent / "rc2"
DIGEST = "2db6b1701499c6898828939e8ae7ec5e11b73f8783ab965f6b3153cc02edb8dd"


def check(root):
    for job in ("suite", "recovery", "long", "soak"):
        assert (root / job / "binary").read_text().split() == [DIGEST, "bcache"], job
    report(root, DIGEST)
    suite = (root / "suite/suite").read_text().splitlines()
    totals, = [line for line in suite if line.startswith("listed=")]
    assert totals == "listed=0 picked=1366 executed=1366 passed=1362 failed=4 skipped=0 refused=0"
    failures = [suite[i-1] for i, line in enumerate(suite) if line.startswith("  fail cases=")]
    assert sorted(line.split(".")[1] for line in failures) == ["debug", "debug", "options", "starting"]
    recovery = root / "recovery"
    assert (recovery / "full_sync").read_text().endswith("full sync integrity OK\n")
    assert (recovery / "container").read_text().endswith(
        "Recovered acknowledged data after SIGKILL with appendfsync always.\n")
    faults = (recovery / "writeback").read_text().splitlines()
    assert all(err + " OK" in faults for err in ("ENOSYS", "EPERM", "EIO", "ENOSPC"))
    sync = (recovery / "power_cut").read_text().splitlines()
    assert "group sync failure withheld both replies OK" in sync
    assert "directory failure after OK" in sync
    client = (recovery / "check_flows").read_text().splitlines()
    assert client[0] == "redis-py 6.4.0"
    expected = {(server, proto, case, "ok") for server in ("redis-server", "bcache")
                for proto in ("2", "3") for case in ("sessions", "watched", "rotate", "profile", "limiter")}
    assert len(client) == 1 + len(expected)
    assert {(Path(binary).name, *args) for binary, *args in
            (row.split() for row in client[1:])} == expected
    assert (root / "long/hour").read_text().splitlines()[-2:] == [
        "verified bcache 49152 16384", "verified redis 49152 16384"]
    soak = root / "soak/soak"
    with soak.open() as data:
        assert data.readline().split()[:4] == ["schedule", "60000", "26", "2"]
    table = subprocess.check_output([sys.executable, str(ROOT.parents[1] / "soak_report.py"),
                                     str(soak)], text=True)
    assert table == (root / "soak/table").read_text()
    print(table, end="")
    print("Release blocked.", totals)
    print(*failures, sep="\n")


if __name__ == "__main__":
    check(ROOT)
