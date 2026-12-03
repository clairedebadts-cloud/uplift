"""Offline tenancy tests: the service-role writer can never write or read outside its workspace."""
import pytest

from uplift import config, control
from uplift.tenancy import CONFLICT, CrossWorkspaceWrite, WorkspaceWriter

WS_A = "11111111-1111-4111-8111-111111111111"
WS_B = "22222222-2222-4222-8222-222222222222"


class _Res:
    def __init__(self, data):
        self.data = data


class RecordingClient:
    def __init__(self):
        self.calls = []

    def table(self, name):
        self.calls.append(("table", name))
        return self

    def upsert(self, rows, on_conflict=None):
        self.calls.append(("upsert", rows, on_conflict))
        return self

    def select(self, cols):
        self.calls.append(("select", cols))
        return self

    def eq(self, col, val):
        self.calls.append(("eq", col, val))
        return self

    def execute(self):
        return _Res([])


@pytest.mark.parametrize("table", sorted(CONFLICT))
def test_upsert_sets_workspace_on_rows_and_conflict_key(table):
    c = RecordingClient()
    WorkspaceWriter(c, WS_A).upsert(table, [{"x": 1}, {"x": 2}])
    _, rows, on_conflict = next(call for call in c.calls if call[0] == "upsert")
    assert all(r["workspace_id"] == WS_A for r in rows)
    assert on_conflict.split(",")[0] == "workspace_id"


def test_row_of_other_workspace_is_refused():
    with pytest.raises(CrossWorkspaceWrite):
        WorkspaceWriter(RecordingClient(), WS_A).upsert("alerts", [{"alert_id": "a", "workspace_id": WS_B}])


def test_select_is_always_filtered_by_workspace():
    c = RecordingClient()
    WorkspaceWriter(c, WS_B).select("alerts", "alert_id,status")
    assert ("eq", "workspace_id", WS_B) in c.calls


@pytest.mark.parametrize("bad", ["", None, "demo", "1; drop table alerts"])
def test_writer_needs_a_real_workspace_id(bad):
    with pytest.raises((ValueError, TypeError, AttributeError)):
        WorkspaceWriter(RecordingClient(), bad)


def test_pause_check_is_per_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOG_DIR", tmp_path)
    c = RecordingClient()
    assert control.paused(c, WS_A) is True  # no row for this workspace -> fail closed
    assert ("eq", "workspace_id", WS_A) in c.calls
    c2 = RecordingClient()
    control.paused(c2)
    assert ("eq", "workspace_id", config.DEMO_WORKSPACE_ID) in c2.calls
