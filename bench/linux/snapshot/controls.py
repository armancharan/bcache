"""Exercise the snapshot verifier against wrong, same-size restored datasets."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time_ns

import snapshot as s


def control(binary, fault):
    deadline = time_ns() // 1000000 + 7200000
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        with s.running(binary, folder) as client:
            s.write(client, False, deadline)
            s.write(client, True, deadline)
            s.verify(client, True, deadline)
            key, value, when = s.record(0, True, deadline)
            if fault == "deadline":
                assert client.pexpireat(key, when + 1)
            elif fault == "value":
                assert client.set(key, value[::-1], xx=True, keepttl=True)
            elif fault == "retired":
                assert client.rename(key, s.record(0, False, deadline)[0])
            else:
                raise ValueError(fault)
            assert client.save()
        with s.running(s.REDIS, folder) as client:
            assert client.dbsize() == s.COUNT
            try:
                s.verify(client, True, deadline)
            except AssertionError as error:
                assert error.args == (0,)
                print("rejected", Path(binary).name, fault, flush=True)
            else:
                raise AssertionError(f"missed {fault}")


if __name__ == "__main__":
    s.COUNT = 2 * s.BATCH
    for writer in (s.REDIS, s.CANDIDATE):
        for case in ("deadline", "value", "retired"):
            control(writer, case)
