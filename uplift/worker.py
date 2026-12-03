"""Uplift worker: runs one workspace's pipeline per job from the Supabase jobs table.

Run locally:  .venv/bin/python -m uplift.worker            (polls every 20 s, Ctrl-C to stop)
              .venv/bin/python -m uplift.worker --once     (one job, then exit)

Per job, in this order (nothing raw is ever written to Supabase):
 1. Pause check for the job's workspace. Paused -> job "skipped": no pull, no model call.
 2. The workspace's own salt (and Klaviyo key) from Vault via get_workspace_secrets.
 3. A private temporary run directory (mode 0700). Inside it:
    pull (Klaviyo) or download (CSV upload) -> raw.csv, made read-only -> checksum -> copy ->
    tokenise and scrub with the workspace salt -> minimise -> stats and models -> pause re-check
    -> publish aggregates with workspace_id -> raw checksum verified unchanged.
 4. The run directory is deleted (also on failure) and its absence is verified. A CSV upload is
    removed from storage after the run (also on failure).
 5. data_sources gets counts, fields_pulled, notes and last_sync_at, only on success.

The privacy gate stays in front of every model call (uplift.llm.call_json). Logs go to stdout and
hold ids, counts and error categories only, never personal data or secrets.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import stat
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from uplift import config, control, pipeline, publish
from uplift.privacy import minimise
from uplift.sources import csv_upload, klaviyo
from uplift.tenancy import WorkspaceWriter

POLL_SECONDS = 20
UPLOAD_BUCKET = "uploads"
NEUTRAL_CONTEXT = {"goals_2027": "No company goals entered yet."}


class RunDirNotDeleted(RuntimeError):
    pass


def log(event: str, **fields) -> None:
    print(json.dumps({"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "event": event, **fields}), flush=True)


@contextlib.contextmanager
def run_dir():
    """Private temp dir for one run. Deleted on exit, success or failure; deletion is verified."""
    path = Path(tempfile.mkdtemp(prefix="uplift_run_"))
    os.chmod(path, stat.S_IRWXU)
    try:
        yield path
    finally:
        def _writable(func, p, _exc):
            os.chmod(p, stat.S_IRWXU)
            func(p)
        shutil.rmtree(path, onerror=_writable)
        if path.exists():
            raise RunDirNotDeleted("temporary run directory still exists")
        log("run_dir_deleted")


def safe_error(exc: BaseException) -> str:
    """Error text for the jobs table: our own messages are written to be data-free; anything
    else is reduced to the exception class name."""
    if isinstance(exc, (klaviyo.PullFailed, csv_upload.InvalidUpload, pipeline.RawFileChanged)):
        return f"{type(exc).__name__}: {exc}"[:300]
    return type(exc).__name__


# ---- Supabase access (service role) -------------------------------------------------------

def secrets_for(client, workspace_id: str) -> tuple[bytes, str | None]:
    rows = client.rpc("get_workspace_secrets", {"p_workspace_id": workspace_id}).execute().data or []
    if not rows or not rows[0].get("salt"):
        raise RuntimeError("workspace salt missing")
    return bytes.fromhex(rows[0]["salt"]), rows[0].get("klaviyo_key")


def finish(client, job_id: int, status: str, error: str | None = None) -> None:
    client.table("jobs").update({"status": status, "error": error,
                                 "finished_at": datetime.now(timezone.utc).isoformat()}).eq("id", job_id).execute()


def update_source(client, source_id: str, **fields) -> None:
    client.table("data_sources").update(fields).eq("id", source_id).execute()


# ---- sources -----------------------------------------------------------------------------

def workspace_settings(client, workspace_id: str) -> dict:
    """Time zone and attribution window of the workspace (defaults if the row has none)."""
    rows = (client.table("workspaces").select("timezone,attribution_days")
            .eq("id", workspace_id).execute().data or [])
    row = rows[0] if rows else {}
    return {"timezone": row.get("timezone") or config.DEFAULT_TIMEZONE,
            "attribution_days": row.get("attribution_days", config.DEFAULT_ATTRIBUTION_DAYS)}


def fetch_klaviyo(source: dict, key: str | None, raw: Path, pull_fn=klaviyo.pull, ws_settings: dict | None = None):
    if not key:
        raise klaviyo.PullFailed("no Klaviyo key connected")
    last = source.get("last_sync_at")
    last_dt = datetime.fromisoformat(last.replace("Z", "+00:00")) if last else None
    res = pull_fn(key, {**(source.get("settings") or {}), **(ws_settings or {})}, last_dt)
    if res.df is None:
        return None, res
    res.df.to_csv(raw, index=False)
    return raw, res


def fetch_csv(client, workspace_id: str, raw: Path, uploads: list[str]) -> Path | None:
    """Newest upload of the workspace -> raw. Every listed upload is added to `uploads` first, so
    the caller deletes them all after the run even if download or validation fails."""
    store = client.storage.from_(UPLOAD_BUCKET)
    files = [f for f in (store.list(workspace_id) or []) if str(f.get("name", "")).endswith(".csv")]
    uploads.extend(f"{workspace_id}/{f['name']}" for f in files)
    if not files:
        return None
    newest = max(files, key=lambda f: f.get("created_at") or "")
    raw.write_bytes(store.download(f"{workspace_id}/{newest['name']}"))
    csv_upload.validate(raw)
    return raw


def csv_tests(settings: dict) -> dict:
    """CSV uploads use the canonical test slots: test_1_variant is an email test, test_2_variant
    a push test (documented in the README). Baseline and minimum uplift come from the source settings."""
    base = float(settings.get("baseline_rate") or 0.04)
    uplift = float(settings.get("min_uplift") or 0.25)
    desc = ("A/B test from the uploaded export. Metric: conversion (purchase) per {ch} sent. "
            "Opens are tracked but never decide.")
    return {"test_1": {"name": "Email test (test_1)", "variant_col": "test_1_variant", "channel": "email",
                       "description": desc.format(ch="email"), "baseline_rate": base, "min_uplift": uplift},
            "test_2": {"name": "Push test (test_2)", "variant_col": "test_2_variant", "channel": "push",
                       "description": desc.format(ch="push"), "baseline_rate": base, "min_uplift": uplift}}


# ---- one job -------------------------------------------------------------------------------

def run_job(client, job: dict, use_models: bool = True, pull_fn=klaviyo.pull) -> str:
    ws = job["workspace_id"]
    log("job_started", job=job["id"], workspace=ws)
    if control.paused(client, ws):
        finish(client, job["id"], "skipped", "paused")
        log("job_skipped_paused", job=job["id"], workspace=ws)
        return "skipped"

    sources = (client.table("data_sources").select("id,kind,status,last_sync_at,settings")
               .eq("workspace_id", ws).execute().data or [])
    source = next((s for s in sources if s["kind"] == "klaviyo" and s["status"] != "not_connected"), None) \
        or next((s for s in sources if s["kind"] == "csv" and s["status"] != "not_connected"), None)
    if source is None:
        finish(client, job["id"], "failed", "no connected data source")
        return "failed"

    uploads: list[str] = []
    try:
        salt, key = secrets_for(client, ws)
        update_source(client, source["id"], status="syncing")
        with run_dir() as tmp:
            raw = tmp / "raw.csv"
            result = None
            if source["kind"] == "klaviyo":
                got, result = fetch_klaviyo(source, key, raw, pull_fn, workspace_settings(client, ws))
            else:
                got = fetch_csv(client, ws, raw, uploads)
            if got is None:
                update_source(client, source["id"], status="ok",
                              notes=(result.notes if result else ["no new upload"]))
                finish(client, job["id"], "done", None)
                log("job_done_nothing_new", job=job["id"], workspace=ws)
                return "done"
            os.chmod(raw, stat.S_IRUSR)                       # raw is read-only from here on
            cleaned, report = pipeline.process(salt=salt, src=raw, work_dir=tmp / "work",
                                               clean_dir=tmp / "clean")
            df = minimise(cleaned)
            writer = WorkspaceWriter(client, ws)
            existing = {r["alert_id"]: r["status"] for r in writer.select("alerts", "alert_id,status")}
            ctx = {r["key"]: r["value"] for r in writer.select("company_context", "key,value")} or NEUTRAL_CONTEXT
            tests_cfg = result.tests if result is not None else csv_tests(source.get("settings") or {})
            if control.paused(client, ws):                    # pause before any model call
                finish(client, job["id"], "skipped", "paused")
                update_source(client, source["id"], status="ok")
                return "skipped"
            rows, info = publish.compute(df, report, ctx, existing, use_models, tests_cfg,
                                         persist_cache=False, tolerant=True)
            if control.paused(client, ws):                    # and right before writing
                finish(client, job["id"], "skipped", "paused")
                update_source(client, source["id"], status="ok")
                return "skipped"
            publish.write(writer, rows)
            counts = {**(result.counts if result else {"rows": int(len(df))}),
                      **{f"published_{t}": len(r) for t, r in rows.items()}}
        update_source(client, source["id"], status="ok", counts=counts,
                      fields_pulled=(result.fields_pulled if result else
                                     ["csv." + c for c in pipeline.RAW_COLUMNS]),
                      notes=((result.notes if result else []) + info["notes"])[:50],
                      last_sync_at=(result.window_end if result else datetime.now(timezone.utc)).isoformat())
        finish(client, job["id"], "done", None)
        log("job_done", job=job["id"], workspace=ws, rows=counts.get("rows"),
            explanations=f"{info['explanations_ok']}/{info['explanations_total']}")
        return "done"
    except Exception as exc:  # a failed run publishes nothing more and records a data-free error
        err = safe_error(exc)
        with contextlib.suppress(Exception):
            update_source(client, source["id"], status="error")
        finish(client, job["id"], "failed", err)
        log("job_failed", job=job["id"], workspace=ws, error=err)
        return "failed"
    finally:
        if uploads:
            with contextlib.suppress(Exception):
                client.storage.from_(UPLOAD_BUCKET).remove(uploads)
                log("uploads_deleted", workspace=ws, files=len(uploads))


def claim(client) -> dict | None:
    rows = client.rpc("claim_job", {}).execute().data or []
    return rows[0] if rows else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="process at most one job, then exit")
    ap.add_argument("--no-models", action="store_true", help="stats only, no model calls")
    args = ap.parse_args()
    client = publish.supabase_client()
    log("worker_started", poll_seconds=POLL_SECONDS)
    while True:
        job = claim(client)
        if job:
            run_job(client, job, use_models=not args.no_models)
        if args.once:
            return
        if not job:
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
