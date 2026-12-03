"""Live tests (staging only) for the jobs queue: Sync now, isolation, worker-only claim."""
from __future__ import annotations

import pytest
from postgrest.exceptions import APIError

from tests.test_tenancy_live import env, pytestmark  # noqa: F401


def _connect_csv(env, who):
    env["s"][who].rpc("enable_csv_source", {"p_workspace_id": env["ws"][who]}).execute()


def test_sync_now_creates_one_job_per_workspace(env):
    _connect_csv(env, "a")
    a, ws_a = env["s"]["a"], env["ws"]["a"]
    j1 = a.rpc("request_sync", {"p_workspace_id": ws_a}).execute().data
    j2 = a.rpc("request_sync", {"p_workspace_id": ws_a}).execute().data
    assert j1 == j2                                      # second click returns the open job
    rows = a.table("jobs").select("id,status,workspace_id").eq("id", j1).execute().data
    assert rows and rows[0]["status"] == "queued"


def test_user_cannot_request_or_see_other_workspace_jobs(env):
    _connect_csv(env, "b")
    a, b = env["s"]["a"], env["s"]["b"]
    with pytest.raises(APIError):
        a.rpc("request_sync", {"p_workspace_id": env["ws"]["b"]}).execute()
    jb = b.rpc("request_sync", {"p_workspace_id": env["ws"]["b"]}).execute().data
    assert a.table("jobs").select("id").eq("id", jb).execute().data == []


def test_users_cannot_claim_or_write_jobs(env):
    a, ws_a = env["s"]["a"], env["ws"]["a"]
    with pytest.raises(APIError):
        a.rpc("claim_job", {}).execute()
    with pytest.raises(APIError):
        a.table("jobs").insert({"workspace_id": ws_a, "kind": "sync"}).execute()


def test_worker_claims_with_service_role(env):
    _connect_csv(env, "a")
    env["s"]["a"].rpc("request_sync", {"p_workspace_id": env["ws"]["a"]}).execute()
    claimed = env["svc"].rpc("claim_job", {}).execute().data
    assert claimed and claimed[0]["status"] == "running"
    env["svc"].table("jobs").update({"status": "done"}).eq("id", claimed[0]["id"]).execute()
