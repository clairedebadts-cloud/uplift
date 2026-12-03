"""Worker tests with an in-memory fake Supabase. All data is synthetic; nothing leaves the process."""
from __future__ import annotations

import io
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from uplift import config, control, llm, worker
from uplift.generate_data import generate
from uplift.sources import klaviyo as kl
from tests.test_klaviyo import KEY, NOW, FakeKlaviyo

WS_A = "11111111-1111-4111-8111-111111111111"
WS_B = "22222222-2222-4222-8222-222222222222"
SALT_HEX = "ab" * 32


class _Res:
    def __init__(self, data):
        self.data = data

    def execute(self):
        return self


class Query:
    def __init__(self, db, table):
        self.db, self.table, self.filters, self.op, self.payload = db, table, [], "select", None

    def select(self, *_a, **_k):
        self.op = "select"
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def upsert(self, rows, on_conflict=None):
        self.op, self.payload = "upsert", rows
        self.db.upserts.append((self.table, rows, on_conflict))
        return self

    def eq(self, col, val):
        self.filters.append((col, val))
        return self

    def _match(self, row):
        return all(str(row.get(c)) == str(v) for c, v in self.filters)

    def execute(self):
        rows = self.db.tables.setdefault(self.table, [])
        if self.op == "select":
            return _Res([dict(r) for r in rows if self._match(r)])
        if self.op == "update":
            for r in rows:
                if self._match(r):
                    r.update(self.payload)
            return _Res([])
        return _Res([])


class Bucket:
    def __init__(self, files):
        self.files, self.removed = files, []

    def list(self, folder):
        return [{"name": k.split("/", 1)[1], "created_at": "2026-12-03T10:00:00Z"}
                for k in self.files if k.startswith(folder + "/")]

    def download(self, path):
        return self.files[path]

    def remove(self, paths):
        self.removed += paths
        for p in paths:
            self.files.pop(p, None)


class FakeSupabase:
    def __init__(self, paused=None, files=None, sources=None):
        paused = paused or {}
        self.upserts, self.rpcs = [], []
        self.tables = {
            "system_state": [{"workspace_id": WS_A, "paused": paused.get(WS_A, False)},
                             {"workspace_id": WS_B, "paused": paused.get(WS_B, False)}],
            "data_sources": sources if sources is not None else [
                {"id": "src-a", "workspace_id": WS_A, "kind": "csv", "status": "connected",
                 "last_sync_at": None, "settings": {}},
                {"id": "src-b", "workspace_id": WS_B, "kind": "klaviyo", "status": "connected",
                 "last_sync_at": None, "settings": {"feedback_metric": "Submitted Feedback"}}],
            "jobs": [{"id": 1, "workspace_id": WS_A, "status": "running"},
                     {"id": 2, "workspace_id": WS_B, "status": "running"}],
            "alerts": [], "company_context": [],
            "workspaces": [{"id": WS_A, "timezone": "Europe/Berlin", "attribution_days": 3},
                           {"id": WS_B, "timezone": "Europe/Berlin", "attribution_days": 3}],
        }
        self.bucket = Bucket(files or {})
        self.storage = self

    def from_(self, _name):
        return self.bucket

    def table(self, name):
        return Query(self, name)

    def rpc(self, name, params):
        self.rpcs.append(name)
        assert name == "get_workspace_secrets"
        key = KEY if params["p_workspace_id"] == WS_B else None
        return _Res([{"salt": SALT_HEX, "klaviyo_key": key}])

    def job(self, jid):
        return next(j for j in self.tables["jobs"] if j["id"] == jid)

    def source(self, sid):
        return next(s for s in self.tables["data_sources"] if s["id"] == sid)


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    made = []
    real = tempfile.mkdtemp

    def mkdtemp(*a, **k):
        made.append(Path(real(*a, dir=tmp_path, **{x: y for x, y in k.items() if x != "dir"})))
        return str(made[-1])
    monkeypatch.setattr(worker.tempfile, "mkdtemp", mkdtemp)
    return made


@pytest.fixture
def no_models(monkeypatch):
    calls = []
    monkeypatch.setattr(llm, "_raw_call", lambda *a, **k: calls.append(a) or ("{}", 1, 1))
    return calls


def csv_bytes(n=3000):
    buf = io.StringIO()
    generate().head(n).to_csv(buf, index=False)
    return buf.getvalue().encode()


def kl_pull(fake=None):
    fake = fake or FakeKlaviyo()
    return lambda key, settings, last: kl.pull(key, settings, last, now=NOW,
                                               transport=httpx.MockTransport(fake), sleep=lambda s: None)


OUTPUT = {"tests", "test_daily", "test_breakdown", "privacy_report", "theme_daily", "alerts"}


def test_csv_job_publishes_only_aggregates_for_its_workspace(isolate, no_models):
    db = FakeSupabase(files={f"{WS_A}/export.csv": csv_bytes()})
    assert worker.run_job(db, db.job(1), use_models=False) == "done"
    tables = {t for t, _, _ in db.upserts}
    assert tables <= OUTPUT and "tests" in tables
    assert "sample_preview" not in tables and "company_context" not in tables   # never for customers
    for table, rows, on_conflict in db.upserts:
        assert all(r["workspace_id"] == WS_A for r in rows), table
        assert on_conflict.startswith("workspace_id,")
    # raw tokens / identifiers never reach Supabase
    text = repr(db.upserts)
    assert "tok_" not in text and "@" not in text and "CUST" not in text
    assert db.job(1)["status"] == "done" and db.source("src-a")["status"] == "ok"
    assert db.bucket.removed == [f"{WS_A}/export.csv"] and db.bucket.files == {}
    assert isolate and not any(p.exists() for p in isolate)          # run dir deleted
    assert no_models == []


def test_klaviyo_job_end_to_end(isolate, no_models):
    db = FakeSupabase()
    assert worker.run_job(db, db.job(2), use_models=False, pull_fn=kl_pull()) == "done"
    src = db.source("src-b")
    assert src["status"] == "ok" and src["last_sync_at"].startswith("2026-12-03")
    assert "profile.properties" in src["fields_pulled"] and "profile.email" not in src["fields_pulled"]
    assert src["counts"]["events_received"] == 5
    assert all(r["workspace_id"] == WS_B for _, rows, _ in db.upserts for r in rows)
    assert not any(p.exists() for p in isolate)


def test_failed_pull_publishes_nothing_and_cleans_up(isolate, no_models):
    db = FakeSupabase()
    fake = FakeKlaviyo(fail_first=[httpx.Response(401)])
    assert worker.run_job(db, db.job(2), use_models=False, pull_fn=kl_pull(fake)) == "failed"
    assert db.upserts == []
    assert db.job(2)["status"] == "failed" and "401" in db.job(2)["error"] and KEY not in db.job(2)["error"]
    assert db.source("src-b")["status"] == "error" and db.source("src-b").get("last_sync_at") is None
    assert not any(p.exists() for p in isolate)


def test_crash_mid_pipeline_deletes_run_dir_and_upload(isolate, no_models, monkeypatch):
    db = FakeSupabase(files={f"{WS_A}/export.csv": csv_bytes(500)})
    monkeypatch.setattr(worker.publish, "compute", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert worker.run_job(db, db.job(1), use_models=False) == "failed"
    assert db.job(1)["error"] == "RuntimeError"           # class name only, never a message
    assert db.upserts == [] and db.bucket.files == {}
    assert isolate and not any(p.exists() for p in isolate)


def test_invalid_upload_is_deleted_and_reported(isolate, no_models):
    db = FakeSupabase(files={f"{WS_A}/bad.csv": b"email,phone\nanna@example.com,+4917012345\n"})
    assert worker.run_job(db, db.job(1), use_models=False) == "failed"
    assert "InvalidUpload" in db.job(1)["error"] and "anna" not in db.job(1)["error"]
    assert db.bucket.files == {} and db.upserts == []


def test_pause_blocks_one_workspace_only(isolate, no_models):
    db = FakeSupabase(paused={WS_B: True}, files={f"{WS_A}/export.csv": csv_bytes()})
    pulled = []
    assert worker.run_job(db, db.job(2), use_models=True,
                          pull_fn=lambda *a: pulled.append(1)) == "skipped"
    assert pulled == [] and no_models == [] and db.upserts == [] and "get_workspace_secrets" not in db.rpcs
    assert db.job(2)["status"] == "skipped"
    assert worker.run_job(db, db.job(1), use_models=True) == "done"   # A is not paused: models run
    assert no_models, "workspace A should have made model calls"


def test_pause_during_run_stops_before_model_calls(isolate, no_models, monkeypatch):
    db = FakeSupabase(files={f"{WS_A}/export.csv": csv_bytes(500)})
    answers = iter([False, True])        # not paused at start, paused before the model step
    monkeypatch.setattr(worker.control, "paused", lambda c, ws: next(answers))
    assert worker.run_job(db, db.job(1), use_models=True) == "skipped"
    assert no_models == [] and db.upserts == []
    assert not any(p.exists() for p in isolate)


def test_nothing_new_publishes_nothing(isolate, no_models):
    sources = [{"id": "src-b", "workspace_id": WS_B, "kind": "klaviyo", "status": "ok",
                "last_sync_at": "2026-12-03T11:00:00+00:00", "settings": {}}]
    db = FakeSupabase(sources=sources)
    assert worker.run_job(db, db.job(2), use_models=False, pull_fn=kl_pull()) == "done"
    assert db.upserts == [] and "no new events since the last sync" in db.source("src-b")["notes"]


def test_run_dir_is_private_and_removed_even_with_read_only_files(isolate):
    with worker.run_dir() as d:
        assert (d.stat().st_mode & 0o777) == 0o700
        f = d / "raw.csv"
        f.write_text("x")
        f.chmod(0o400)
    assert not d.exists()


def test_safe_error_never_carries_arbitrary_messages():
    assert worker.safe_error(ValueError("anna@example.com")) == "ValueError"
    assert "401" in worker.safe_error(kl.PullFailed("klaviyo returned 401 on /events"))


def test_klaviyo_job_passes_workspace_time_zone_and_window(isolate, no_models):
    db = FakeSupabase()
    db.tables["workspaces"][1].update({"timezone": "America/New_York", "attribution_days": 5})
    seen = {}

    def capture(key, settings, last):
        seen.update(settings)
        return kl_pull()(key, settings, last)
    assert worker.run_job(db, db.job(2), use_models=False, pull_fn=capture) == "done"
    assert seen["timezone"] == "America/New_York" and seen["attribution_days"] == 5
    assert seen["feedback_metric"] == "Submitted Feedback"          # source settings kept
