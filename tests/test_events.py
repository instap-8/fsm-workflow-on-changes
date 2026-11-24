from fsm_workflow_on_changes.instap import events

STREAM = """event: ready
data: {}

: ping

event: update
data: {"slug":"p1","workflow":"w","wake_at":"2026-11-03T14:00:00.1234+00:00"}

event: end
data: {"reason":"limit"}

"""


def test_events_skip_pings_and_parse_data():
    assert list(events(iter(STREAM.split("\n")))) == [
        ("ready", {}),
        ("update", {"slug": "p1", "workflow": "w", "wake_at": "2026-11-03T14:00:00.1234+00:00"}),
        ("end", {"reason": "limit"}),
    ]


def test_unfinished_block_is_not_an_event():
    assert list(events(iter(["event: update", 'data: {"slug":"p1"}']))) == []
