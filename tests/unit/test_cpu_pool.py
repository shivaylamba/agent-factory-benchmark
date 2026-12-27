import threading
import time

from cnf.sandbox.docker_runner import _CpuPool


def test_a_large_request_is_not_starved_by_small_ones():
    pool, order = _CpuPool(4), []

    def use(name, n, hold):
        with pool.take(n):
            order.append(name)
            time.sleep(hold)

    threads = []
    for name, n in [("small-1", 1), ("gate", 4), ("small-2", 1), ("small-3", 1)]:
        threads.append(threading.Thread(target=use, args=(name, n, 0.05)))
        threads[-1].start()
        time.sleep(0.01)
    for t in threads:
        t.join(5)
    assert order[:2] == ["small-1", "gate"] and pool.free == 4 and not pool.queue


def test_cpus_come_back_after_an_error():
    pool = _CpuPool(2)
    try:
        with pool.take(2):
            raise ValueError
    except ValueError:
        pass
    assert pool.free == 2
