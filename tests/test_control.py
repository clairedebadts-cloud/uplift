import pytest

from uplift import config, control


class _Res:
    def __init__(self, data):
        self.data = data


class FakeClient:
    """Mimics client.table(...).select(...).eq(...).execute()."""

    def __init__(self, data=None, fail=False):
        self._data, self._fail = data, fail

    def table(self, name):
        assert name == "system_state"
        return self

    def select(self, *_):
        return self

    def eq(self, *_):
        return self

    def execute(self):
        if self._fail:
            raise ConnectionError("down")
        return _Res(self._data)


@pytest.fixture(autouse=True)
def tmp_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOG_DIR", tmp_path)
    return tmp_path


def test_not_paused(tmp_logs):
    assert control.paused(FakeClient([{"paused": False}])) is False
    assert not (tmp_logs / "pipeline.log").exists()


def test_paused_logs_skip(tmp_logs):
    assert control.paused(FakeClient([{"paused": True}])) is True
    assert "skipped: paused" in (tmp_logs / "pipeline.log").read_text()


@pytest.mark.parametrize("client", [FakeClient(fail=True), FakeClient(data=[])])
def test_fails_closed(client, tmp_logs):
    assert control.paused(client) is True
    assert "skipped: paused" in (tmp_logs / "pipeline.log").read_text()
