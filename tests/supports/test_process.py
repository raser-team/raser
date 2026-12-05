import threading
import time

import pytest

from raser.supports import process


@pytest.fixture(autouse=True)
def callbacks_of_the_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty list of callbacks: what the runtimes of other tests
    registered stays for the end of the session."""
    monkeypatch.setattr(process, "_callbacks", [])


def test_close_runs_every_callback_once_latest_first() -> None:
    ran: list[str] = []
    process.at_process_end(lambda: ran.append("first"))
    process.at_process_end(lambda: ran.append("second"))

    process.close()
    process.close()

    assert ran == ["second", "first"]


def test_a_callback_that_closes_runs_the_others_and_nothing_twice() -> None:
    ran: list[str] = []

    def closing() -> None:
        ran.append("second")
        process.close()
        ran.append("second is back")

    process.at_process_end(lambda: ran.append("first"))
    process.at_process_end(closing)

    process.close()

    assert ran == ["second", "first", "second is back"]


def test_a_callback_that_fails_is_not_run_again_and_the_earlier_ones_wait() -> None:
    ran: list[str] = []

    def interrupted() -> None:
        ran.append("second")
        raise KeyboardInterrupt

    process.at_process_end(lambda: ran.append("first"))
    process.at_process_end(interrupted)

    with pytest.raises(KeyboardInterrupt):
        process.close()
    assert ran == ["second"]

    process.close()
    assert ran == ["second", "first"]


def test_closes_of_several_threads_run_a_callback_once() -> None:
    ran: list[int] = []
    failed: list[BaseException] = []
    together = threading.Barrier(4)

    def slow() -> None:
        ran.append(threading.get_ident())
        time.sleep(0.05)  # the other threads close meanwhile

    def close() -> None:
        together.wait()
        try:
            process.close()
        except BaseException as error:
            failed.append(error)

    process.at_process_end(slow)
    threads = [threading.Thread(target=close) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(ran) == 1
    assert failed == []
