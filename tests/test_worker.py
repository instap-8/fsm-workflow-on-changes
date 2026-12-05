import re
import threading
import time
from collections import Counter

from fsm_workflow_on_changes import HandlerError, worker
from fsm_workflow_on_changes.worker import Worker, claimable


class FakeApi:
    """`instap.post` z kolejką odpowiedzi `claim_process`; zapamiętuje resztę wywołań. Funkcje
    blokady odpowiadają True (blokada dalej tego workera), chyba że `replies` mówi inaczej."""

    def __init__(self, claims):
        self.claims = list(claims)
        self.claimed = []
        self.calls = []
        self.replies = {"rpc/touch_process": True, "rpc/complete_process": True, "rpc/fail_process": True}

    def post(self, context, path, body, params=None, headers=None):
        if path == "rpc/claim_process":
            self.claimed.append(body["p_workflow"])
            return self.claims.pop(0) if self.claims else []
        self.calls.append((path, body))
        return self.replies.get(path)


def claim(slug="p1", state="s1", payload=None, token=None):
    """Odpowiedź `claim_process`; bez `token` taka, jaką daje instancja sprzed żetonów blokady."""
    process = {"process_slug": slug, "current_state": state, "payload": payload, "data": {}}
    return [{**process, "lock_token": token, "attempt": 1} if token else process]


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


def test_lock_token_finishes_through_complete_process(monkeypatch):
    done = ("go", {"n": 1, "wake_at": "2026-12-05T06:00:00Z"})
    w, api = subject(monkeypatch, {"w": {"s1": lambda slug, payload, data: done}}, [claim(token="t1")])
    assert w.work("w") is True
    # Jedno wywołanie: przejście i `wake_at` w tej samej transakcji, tylko dla tej blokady.
    assert api.calls == [
        (
            "rpc/complete_process",
            {"p_process": "p1", "p_token": "t1", "p_action": "go", "p_payload": done[1], "p_wake_at": "2026-12-05T06:00:00Z"},
        )
    ]


def test_result_of_a_lost_lock_is_dropped(monkeypatch):
    w, api = subject(monkeypatch, {"w": {"s1": lambda slug, payload, data: ("go", None)}}, [claim(token="t1")])
    api.replies["rpc/complete_process"] = False
    assert w.work("w") is True
    # Proces ma już innego workera: ani przejścia, ani błędu od tego.
    assert [path for path, _ in api.calls] == ["rpc/complete_process"]


def test_failure_carries_the_lock_token(monkeypatch):
    def boom(slug, payload, data):
        raise RuntimeError("no network")

    w, api = subject(monkeypatch, {"w": {"s1": boom}}, [claim(token="t1")])
    w.work("w")
    [(path, body)] = api.calls
    assert path == "rpc/fail_process" and body["p_token"] == "t1"


def test_heartbeat_runs_while_the_handler_works(monkeypatch):
    monkeypatch.setattr(worker, "HEARTBEAT_INTERVAL", 0.01)

    def slow(slug, payload, data):
        time.sleep(0.08)
        return "go", None

    w, api = subject(monkeypatch, {"w": {"s1": slow}}, [claim(token="t1")])
    w.work("w")
    beats = [body for path, body in api.calls if path == "rpc/touch_process"]
    assert len(beats) >= 2 and beats[0] == {"p_process": "p1", "p_token": "t1"}
    assert api.calls[-1][0] == "rpc/complete_process"
    time.sleep(0.05)
    assert api.calls[-1][0] == "rpc/complete_process"  # po końcu handlera cisza


def test_heartbeat_stops_when_the_lock_is_lost(monkeypatch):
    monkeypatch.setattr(worker, "HEARTBEAT_INTERVAL", 0.01)

    def slow(slug, payload, data):
        time.sleep(0.08)
        return "go", None

    w, api = subject(monkeypatch, {"w": {"s1": slow}}, [claim(token="t1")])
    api.replies["rpc/touch_process"] = False
    w.work("w")
    assert [path for path, _ in api.calls].count("rpc/touch_process") == 1


def test_without_lock_token_there_is_no_heartbeat(monkeypatch):
    monkeypatch.setattr(worker, "HEARTBEAT_INTERVAL", 0.01)
    patched = []
    monkeypatch.setattr(worker.instap, "patch", lambda *args: patched.append(args))

    def slow(slug, payload, data):
        time.sleep(0.05)
        return "go", {"wake_at": "2026-12-05T06:00:00Z"}

    w, api = subject(monkeypatch, {"w": {"s1": slow}}, [claim()])
    w.work("w")
    assert [path for path, _ in api.calls] == ["transition"]
    assert patched == [("fsm", "process", {"wake_at": "2026-12-05T06:00:00Z"}, {"slug": "eq.p1"})]


def test_raising_handler_fails_the_process(monkeypatch):
    def boom(slug, payload, data):
        raise RuntimeError("no network")

    w, api = subject(monkeypatch, {"w": {"s1": boom}}, [claim()])
    assert w.work("w") is True
    [(path, body)] = api.calls
    assert path == "rpc/fail_process" and body["p_process"] == "p1"
    # Jedna linia z miejscem w kodzie - ślad stosu idzie do logu, nie do `last_error`, który widać w GUI.
    assert re.fullmatch(r"RuntimeError: no network \(test_worker\.py:\d+\)", body["p_error"])


def test_handler_error_leaves_only_its_message_for_people(monkeypatch):
    def refuse(slug, payload, data):
        raise HandlerError("PCS nie trzyma trybu „Wyłączony”")

    w, api = subject(monkeypatch, {"w": {"s1": refuse}}, [claim()])
    w.work("w")
    [(path, body)] = api.calls
    assert (path, body["p_error"]) == ("rpc/fail_process", "PCS nie trzyma trybu „Wyłączony”")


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
