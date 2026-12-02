"""The raw export is byte-identical after a full run; work copy deleted; steps logged without PII."""
import json
import os

import pytest

from uplift import config, pipeline, publish
from uplift.privacy import find_pii

from tests.test_publish import FakeClient


@pytest.fixture()
def dirs(tmp_path, monkeypatch):
    for name in ["RAW_DIR", "WORK_DIR", "CLEAN_DIR", "LOG_DIR", "CACHE_DIR"]:
        monkeypatch.setattr(config, name, tmp_path / name.lower())
    return tmp_path


def test_raw_byte_identical_after_full_run(dirs, monkeypatch):
    raw = pipeline.ensure_raw_export()
    before_bytes = raw.read_bytes()
    assert not os.access(raw, os.W_OK)                      # created read-only

    monkeypatch.setattr(publish, "supabase_client", lambda: FakeClient(paused=False))
    summary = publish.run(use_models=False)                  # full pipeline, no model calls
    assert summary["tests"] == 2

    assert raw.read_bytes() == before_bytes                   # byte-identical
    assert list(config.WORK_DIR.iterdir()) == []              # working copy deleted
    assert (config.CLEAN_DIR / pipeline.CLEAN_NAME).exists()

    log = (config.LOG_DIR / "privacy_pipeline.jsonl").read_text()
    steps = [json.loads(line)["step"] for line in log.splitlines()]
    for step in ["checksum_recorded", "copied", "tokenised", "scrubbed", "clean_written",
                 "checksum_verified", "working_copy_deleted"]:
        assert step in steps
    assert find_pii(log) == {}                                # no personal data in the log


def test_existing_raw_is_never_overwritten(dirs):
    raw = pipeline.ensure_raw_export()
    stamp = raw.stat().st_mtime_ns
    pipeline.ensure_raw_export()
    pipeline.process(salt=b"t")
    assert raw.stat().st_mtime_ns == stamp


def test_changed_raw_is_detected_and_work_copy_removed(dirs, monkeypatch):
    pipeline.ensure_raw_export()
    real_clean = pipeline.clean

    def tamper(df, salt=None):
        p = pipeline.raw_path()
        os.chmod(p, 0o644)
        with open(p, "a") as f:
            f.write("\n")
        return real_clean(df, salt=salt)

    monkeypatch.setattr(pipeline, "clean", tamper)
    with pytest.raises(pipeline.RawFileChanged):
        pipeline.process(salt=b"t")
    assert list(config.WORK_DIR.iterdir()) == []


def test_wrong_raw_schema_is_refused(dirs):
    config.RAW_DIR.mkdir(parents=True)
    pipeline.raw_path().write_text("customer_id,email\nCUST-000001,a@example.com\n")
    with pytest.raises(ValueError):
        pipeline.process(salt=b"t")
