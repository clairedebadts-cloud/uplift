"""CSV upload source: a workspace uploads its own export to the private `uploads` bucket.

The worker downloads the file into its temporary run directory, validates it here, then runs the
normal privacy pipeline on it. The file is removed from storage after the run (also on failure).

The upload must have exactly the canonical export columns (pipeline.RAW_COLUMNS) in that order.
Extra columns are refused rather than silently kept (data minimisation), and the error message
names the problem, never cell values.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from uplift import config
from uplift.pipeline import RAW_COLUMNS

MAX_BYTES = 50 * 1024 * 1024   # same limit as the bucket
MAX_ROWS = 2_000_000


class InvalidUpload(ValueError):
    """The upload cannot be processed. Message holds the reason only, never data."""


def validate(path: Path) -> dict:
    if path.stat().st_size > MAX_BYTES:
        raise InvalidUpload("file larger than 50 MB")
    try:
        header = pd.read_csv(path, nrows=0).columns.tolist()
    except Exception:
        raise InvalidUpload("not a readable CSV file") from None
    extra = [c for c in header if c not in RAW_COLUMNS]
    missing = [c for c in RAW_COLUMNS if c not in header]
    if extra:
        raise InvalidUpload(f"columns not allowed: {', '.join(extra)}")
    if missing:
        raise InvalidUpload(f"missing columns: {', '.join(missing)}")
    if header != RAW_COLUMNS:
        raise InvalidUpload("columns must be in the documented order")
    df = pd.read_csv(path, usecols=["day", "channel"])
    if len(df) > MAX_ROWS:
        raise InvalidUpload("too many rows")
    if df["day"].isna().any() or not df["day"].between(1, config.N_DAYS).all():
        raise InvalidUpload(f"day must be an integer from 1 to {config.N_DAYS}")
    if not df["channel"].isin(["email", "push", "app", "web"]).all():
        raise InvalidUpload("channel must be one of email, push, app, web")
    return {"rows": int(len(df))}
