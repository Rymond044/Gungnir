"""Wake agent-initiated command requests after committed state changes."""

import threading

condition = threading.Condition()
revision = 0


def notify() -> None:
    global revision
    with condition:
        revision += 1
        condition.notify_all()


def version() -> int:
    with condition:
        return revision


def wait(previous: int, timeout: float) -> None:
    with condition:
        condition.wait_for(lambda: revision != previous, timeout=timeout)
