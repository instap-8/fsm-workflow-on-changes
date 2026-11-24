import threading
import time
from collections import Counter

from fsm_workflow_on_changes import worker
from fsm_workflow_on_changes.worker import Worker, claimable


class FakeApi:
    """`instap.post` z kolejką odpowiedzi `claim_process`; zapamiętuje resztę wywołań."""

    def __init__(self, claims):
        self.claims = list(claims)
        self.claimed = []
        self.calls = []

    def post(self, context, path, body, params=None, headers=None):
        if path == "rpc/claim_process":
            self.claimed.append(body["p_workflow"])
            return self.claims.pop(0) if self.claims else []
        self.calls.append((path, body))
        return None


def claim(slug="p1", state="s1", payload=None):
    return [{"process_slug": slug, "current_state": state, "payload": payload, "data": {}}]


def subject(monkeypatch, handlers, claims):
    api = FakeApi(claims)
    monkeypatch.setattr(worker.instap, "post", api.post)
    return Worker(handlers), api


def test_claimable_has_the_conditions_of_claim_process_except_wake_at():
    query = claimable({"w_a": {"s1": None, "s2": None}, "w_b": {"s3": None}})
    assert query == {
        "workflow": "in.(w_a,w_b)",
        "current_state": "in.(s1,s2,s3)",
        "done": "is.false",
        "locked_by": "is.null",
        "last_error": "is.null",
    }
    # Realtime dostaje pierwszy prosty warunek - ma to być workflow.
    assert next(iter(query)) == "workflow"


def test_handler_result_becomes_a_transition(monkeypatch):
    w, api = subject(monkeypatch, {"w": {"s1": lambda slug, payload, data: ("go", {"n": 1})}}, [claim()])
    assert w.work("w") is True
    assert api.calls == [("transition", {"process": "p1", "action": "go", "payload": {"n": 1}})]
    assert w.work("w") is False  # nic więcej do wzięcia


def test_raising_handler_fails_the_process(monkeypatch):
    def boom(slug, payload, data):
        raise RuntimeError("no network")

    w, api = subject(monkeypatch, {"w": {"s1": boom}}, [claim()])
    assert w.work("w") is True
    [(path, body)] = api.calls
    assert path == "rpc/fail_process" and body["p_process"] == "p1" and "RuntimeError: no network" in body["p_error"]


def test_handler_without_action_fails_the_process(monkeypatch):
    w, api = subject(monkeypatch, {"w": {"s1": lambda slug, payload, data: (None, None)}}, [claim()])
    w.work("w")
    [(path, body)] = api.calls
    assert path == "rpc/fail_process" and "oczekiwano nazwy akcji" in body["p_error"]


def test_event_checks_its_workflow_anything_else_checks_all(monkeypatch):
    w, api = subject(monkeypatch, {"a": {"s1": None}, "b": {"s2": None}}, [])
    monkeypatch.setattr(w.listener, "start", lambda: None)
    rings = [None, {"a"}, None]

    def wait(timeout):
        if not rings:
            w.stopping = True
            return None
        return rings.pop(0)

    monkeypatch.setattr(w.wakeups, "wait", wait)
    w.run()
    # start: a, b; zdarzenie: a; odpytywanie: a, b
    assert Counter(api.claimed) == {"a": 3, "b": 2}


def test_sweep_comes_on_time_under_constant_events(monkeypatch):
    """W każdej rundzie przychodzi zdarzenie z `a`, więc po każdej jakieś czeka w `Wakeups`.
    Przegląd całości ma mimo to wypadać co `POLL_INTERVAL` - tylko on bierze cichy `b`."""
    monkeypatch.setattr(worker, "POLL_INTERVAL", 0.05)
    w = Worker({"a": {"s1": None}, "b": {"s2": None}})
    monkeypatch.setattr(w.listener, "start", lambda: None)
    claimed = Counter()

    def post(context, path, body, params=None, headers=None):
        claimed[body["p_workflow"]] += 1
        w.wakeups.now("a")
        if claimed["b"] == 3:
            w.stopping = True
        time.sleep(0.005)
        return []

    monkeypatch.setattr(worker.instap, "post", post)
    loop = threading.Thread(target=w.run, daemon=True)
    loop.start()
    loop.join(2)
    w.stopping = True
    # Start i dwa przeglądy po nim; zdarzenia z `a` ich nie zjadły.
    assert claimed["b"] == 3


def test_stopping_worker_takes_nothing(monkeypatch):
    w, api = subject(monkeypatch, {"w": {"s1": lambda slug, payload, data: ("go", None)}}, [claim()])
    w.stopping = True
    assert w.work("w") is False
    assert api.claims  # claim_process nie był wołany
