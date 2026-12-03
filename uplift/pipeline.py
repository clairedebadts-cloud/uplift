"""Privacy pipeline, in a fixed order:

1. The raw export in data/raw/ is read-only: never modified, moved or overwritten.
   Its SHA-256 checksum is recorded before processing.
2. It is copied to data/work/; all tokenisation and scrubbing run on the copy only.
3. The clean, minimised output is written to data/clean/.
4. The raw checksum is verified unchanged, then the working copy is deleted (also on failure).
5. Every step is logged to logs/privacy_pipeline.jsonl with counts only, never personal data.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import time
import uuid
from pathlib import Path

import pandas as pd

from uplift import config
from uplift.privacy import clean, minimise

# Versioned name: a new generator schema gets a new raw file; an older export is never overwritten.
RAW_NAME = "crm_export_v2.csv"
RAW_COLUMNS = ["customer_id", "email", "full_name", "street_address", "city", "country", "card_id",
               "account_type", "business_account_id", "signup_date", "day", "channel", "opens",
               "clicks", "purchases", "revenue", "purchase_hour", "test_1_variant", "test_2_variant",
               "feedback_text", "feedback_label"]
CLEAN_NAME = "crm_clean.csv"


class RawFileChanged(RuntimeError):
    """The raw export changed during processing. Nothing downstream may use the output."""


def raw_path() -> Path:
    return config.RAW_DIR / RAW_NAME


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def log_step(step: str, **fields) -> None:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "step": step, **fields}
    with open(config.LOG_DIR / "privacy_pipeline.jsonl", "a") as f:
        f.write(json.dumps(entry) + "\n")


def ensure_raw_export() -> Path:
    """Create the synthetic raw export once if it is missing. An existing file is never touched."""
    path = raw_path()
    if path.exists():
        return path
    from uplift.generate_data import generate
    config.RAW_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    generate().to_csv(tmp, index=False)
    os.replace(tmp, path)
    os.chmod(path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)  # read-only
    log_step("raw_export_created", sha256=sha256(path))
    return path


def read_raw() -> pd.DataFrame:
    """Read-only access to the raw export (used for the 5 masked preview rows)."""
    return pd.read_csv(raw_path(), dtype={"card_id": str})


def process(salt: bytes | None = None, src: Path | None = None, work_dir: Path | None = None,
            clean_dir: Path | None = None) -> tuple[pd.DataFrame, dict[str, int]]:
    """Defaults: the local synthetic export in data/raw/ (Demo). The worker passes a raw file,
    work dir and clean dir inside its temporary run directory, and the workspace's own salt."""
    src = src if src is not None else ensure_raw_export()
    work_dir = work_dir if work_dir is not None else config.WORK_DIR
    clean_dir = clean_dir if clean_dir is not None else config.CLEAN_DIR
    header = pd.read_csv(src, nrows=0).columns.tolist()
    if header != RAW_COLUMNS:
        raise ValueError(f"{src.name} does not match the expected export columns")
    before = sha256(src)
    log_step("checksum_recorded", sha256=before)

    work_dir.mkdir(parents=True, exist_ok=True)
    work = work_dir / f"work_{uuid.uuid4().hex[:8]}.csv"
    try:
        shutil.copyfile(src, work)
        os.chmod(work, stat.S_IRUSR | stat.S_IWUSR)
        log_step("copied", rows_bytes=work.stat().st_size)

        df = pd.read_csv(work, dtype={"card_id": str})
        cleaned, report = clean(df, salt=salt)
        log_step("tokenised", **{k: v for k, v in report.items() if not k.startswith("feedback_text")})
        log_step("scrubbed", **{k: v for k, v in report.items() if k.startswith("feedback_text")})

        out = minimise(cleaned)
        clean_dir.mkdir(parents=True, exist_ok=True)
        out.to_csv(clean_dir / CLEAN_NAME, index=False)
        log_step("clean_written", rows=len(out), columns=len(out.columns))
    finally:
        after = sha256(src)
        if after != before:
            log_step("checksum_mismatch")
            work.unlink(missing_ok=True)
            raise RawFileChanged("raw export changed during processing")
        log_step("checksum_verified", sha256=after)
        work.unlink(missing_ok=True)
        log_step("working_copy_deleted")
    return cleaned, report
