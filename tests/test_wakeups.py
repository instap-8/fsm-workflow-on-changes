import threading
import time

from fsm_workflow_on_changes.wakeups import Wakeups


def test_timeout_means_all_workflows():
    assert Wakeups().wait(0.01) is None


def test_now_returns_only_rung_workflows():
    wakeups = Wakeups()
    wakeups.now("a")
    wakeups.now("b")
    assert wakeups.wait(5) == {"a", "b"}


def test_now_without_name_means_all():
    wakeups = Wakeups()
    wakeups.now("a")
    wakeups.now()
    assert wakeups.wait(5) is None
    assert wakeups.wait(0.01) is None  # nic nie zostało po przeglądzie całości


def test_timeout_already_past_returns_at_once():
    start = time.time()
    assert Wakeups().wait(-1) is None
    assert time.time() - start < 0.1


def test_past_timeout_means_all_even_with_rung_workflows():
    wakeups = Wakeups()
    wakeups.now("a")
    assert wakeups.wait(-1) is None  # pora przeglądu wygrywa z czekającym zdarzeniem
    wakeups.now("b")
    assert wakeups.wait(5) == {"b"}  # "a" weszło do przeglądu, nie czeka osobno


def test_ring_from_another_thread_ends_the_wait():
    wakeups = Wakeups()
    threading.Timer(0.05, wakeups.now, ["a"]).start()
    start = time.time()
    assert wakeups.wait(5) == {"a"}
    assert time.time() - start < 1
