import sys

import pytest

from fsm_workflow_on_changes import handler_files

HANDLE = "def handle(slug, payload, data):\n    return 'go', None\n"


@pytest.fixture
def handlers(tmp_path, monkeypatch):
    """Pusty `handlers/` projektu; instancja zna stany `w/s1` i `w/s2`."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    known = [{"workflow": "w", "slug": "s1"}, {"workflow": "w", "slug": "s2"}]
    monkeypatch.setattr(handler_files.instap, "get", lambda *_: known)
    yield tmp_path / "handlers"
    for name in [name for name in sys.modules if name.split(".")[0] == "handlers"]:
        del sys.modules[name]


def write(root, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def test_states_come_from_workflow_directories(handlers):
    write(handlers, {"__init__.py": "", "w/s1.py": HANDLE, "_shared/util.py": ""})
    loaded = handler_files.load(handlers)
    assert {workflow: list(states) for workflow, states in loaded.items()} == {"w": ["s1"]}
    assert loaded["w"]["s1"]("p1", None, None) == ("go", None)


def test_every_problem_stops_the_start_at_once(handlers):
    write(handlers, {
        "helper.py": "",
        "w/s1.py": HANDLE,
        "w/s2.py": "handle = None\n",
        "w/s3.py": HANDLE,
        "w/s4.py": "import missing_module\n",
    })
    with pytest.raises(SystemExit) as stop:
        handler_files.load(handlers)
    message = str(stop.value)
    assert "helper.py: poza katalogiem workflow" in message
    assert "w/s2.py: nie ma funkcji handle()" in message
    assert "w/s3.py: workflow w nie ma stanu s3" in message
    assert "w/s4.py: ModuleNotFoundError" in message
