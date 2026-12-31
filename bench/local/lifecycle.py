from harness import *
import select


def get(i):
    req = frame(b"GET", key(i))
    expect = bulk(val(i))
    t = (ct.c_uint64 * 1)()
    assert lib.shared(0, 1, 1, req, len(req), expect, len(expect), t) == 0


def parked():
    deadline = time.monotonic() + 0.1
    while not lib.sleeping():
        if time.monotonic() > deadline:
            raise AssertionError("never parked")


with mapped() as (a, b):
    load(b.socket)
    # Deliberately give native producers no control socket. The Python owner
    # alone can open and close a session. A socket wake must fail this check.
    lib.config(-1, 0)
    with burst(a, 1, 64):
        for i in range(200):
            parked()
            get(i)
        parked()
        assert not select.select([a.socket], [], [], 0)[0]
    assert lib.wake_count() == 200 and lib.socket_wakes() == 0
    print(
        "200 forced wakeups without a native socket descriptor, no intermediate acknowledgements"
    )
    for i in range(500):
        with burst(a, 1, 64):
            if i % 3:
                get(i)
            if i % 2:
                parked()
        assert lib.commands() == int(i % 3 != 0)
    assert a("PING") == b"+PONG"
    print("500 immediate and parked closes, optional last GET verified")
    with burst(a, 1, 64):
        get(42)
        parked()
        assert not select.select([a.socket], [], [], 0.05)[0]
        assert select.select([a.socket], [], [], 1)[0]
        assert a.socket.recv(7, socket.MSG_PEEK) == b"+PONG\r\n"
    with burst(a, 1, 64):
        get(43)
    assert a("PING") == b"+PONG"
    print("parked deadline and fresh session passed")
