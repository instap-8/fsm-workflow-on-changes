from fsm_workflow_on_changes import listener
from fsm_workflow_on_changes.listener import Listener


class FakeWakeups:
    def __init__(self):
        self.calls = []

    def now(self, workflow=None):
        self.calls.append(workflow)


def test_ready_rings_all_change_rings_its_workflow_end_returns_reason(monkeypatch):
    wakeups = FakeWakeups()
    stream = [("ready", {}), ("update", {"workflow": "w"}), ("end", {"reason": "limit"})]
    monkeypatch.setattr(listener.instap, "changes", lambda *_: iter(stream))
    subject = Listener({}, wakeups)
    subject.failures = 3
    assert subject.listen() == "limit"
    assert subject.failures == 0  # strumień działał - kolejna próba po pierwszej przerwie
    assert wakeups.calls == [None, "w"]


def test_broken_stream_is_reported_not_raised(monkeypatch):
    def broken(*_):
        raise listener.instap.InstapError("changes fsm/process: 503 INSTAP_UNAVAILABLE")
        yield

    monkeypatch.setattr(listener.instap, "changes", broken)
    assert "503" in Listener({}, FakeWakeups()).listen()
