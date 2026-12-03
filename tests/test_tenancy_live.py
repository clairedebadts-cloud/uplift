"""Live tenant-isolation tests against the STAGING Supabase project (never production).

Skipped unless SUPABASE_TEST_URL, SUPABASE_TEST_ANON_KEY, SUPABASE_TEST_SERVICE_ROLE_KEY and
SUPABASE_TEST_DB_URL are set. Migrations are applied to staging first (scripts/apply_migrations.py).

Two throwaway users A and B each sign in with their own session (anon key + their JWT, exactly
what a browser has) and each creates a workspace. Rows are seeded with the service role. Then:
A cannot read, update or insert anything in B's workspace; anon reads the Demo only; nobody can
write to the Demo. Users and workspaces are deleted afterwards. All data is synthetic.
"""
from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

import pytest

from uplift import config  # loads .env

REQUIRED = ["SUPABASE_TEST_URL", "SUPABASE_TEST_ANON_KEY", "SUPABASE_TEST_SERVICE_ROLE_KEY",
            "SUPABASE_TEST_DB_URL"]
pytestmark = [pytest.mark.live,
              pytest.mark.skipif(not all(os.getenv(k) for k in REQUIRED),
                                 reason="staging Supabase env not set (SUPABASE_TEST_*)")]

DATA_TABLES = ["tests", "test_daily", "test_breakdown", "privacy_report", "sample_preview",
               "theme_daily", "alerts", "decision_log", "company_context", "system_state"]


def _client(key_env: str):
    from supabase import create_client
    return create_client(os.environ["SUPABASE_TEST_URL"], os.environ[key_env])


def _seed(svc, ws: str, tag: str) -> None:
    """Synthetic aggregate rows in every data table of workspace ws."""
    svc.table("tests").upsert({"workspace_id": ws, "test_id": "t1", "name": f"test {tag}"},
                              on_conflict="workspace_id,test_id").execute()
    svc.table("test_daily").upsert({"workspace_id": ws, "test_id": "t1", "day": 1, "users_a": 10,
                                    "conv_a": 1, "users_b": 10, "conv_b": 2, "verdict": "KEEP RUNNING"},
                                   on_conflict="workspace_id,test_id,day").execute()
    svc.table("test_breakdown").upsert({"workspace_id": ws, "test_id": "t1", "account_type": "private",
                                        "day": 1}, on_conflict="workspace_id,test_id,account_type").execute()
    svc.table("privacy_report").upsert({"workspace_id": ws, "field": "email", "removed_count": 3,
                                        "action": "tokenised"}, on_conflict="workspace_id,field").execute()
    svc.table("sample_preview").upsert({"workspace_id": ws, "row_no": 1, "raw": {"_label": "synthetic"},
                                        "clean": {"_label": "synthetic"}, "synthetic": True},
                                       on_conflict="workspace_id,row_no").execute()
    svc.table("theme_daily").upsert({"workspace_id": ws, "day": 1, "theme": "price", "count": 1,
                                     "share": 1.0}, on_conflict="workspace_id,day,theme").execute()
    svc.table("alerts").upsert({"workspace_id": ws, "alert_id": "a1", "behaviour": "b",
                                "status": "pending"}, on_conflict="workspace_id,alert_id").execute()
    svc.table("decision_log").insert({"workspace_id": ws, "ref_type": "alert", "ref_id": "a1",
                                      "decision": "approved", "reason": "synthetic"}).execute()
    svc.table("company_context").upsert({"workspace_id": ws, "key": "k", "value": tag},
                                        on_conflict="workspace_id,key").execute()


@pytest.fixture(scope="module")
def env():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import apply_migrations
    apply_migrations.apply(os.environ["SUPABASE_TEST_DB_URL"])

    svc = _client("SUPABASE_TEST_SERVICE_ROLE_KEY")
    users, sessions, workspaces = {}, {}, {}
    try:
        for name in ("a", "b"):
            email = f"uplift-test-{name}-{secrets.token_hex(4)}@example.com"
            password = secrets.token_urlsafe(24)
            u = svc.auth.admin.create_user({"email": email, "password": password, "email_confirm": True})
            users[name] = u.user.id
            c = _client("SUPABASE_TEST_ANON_KEY")
            c.auth.sign_in_with_password({"email": email, "password": password})
            sessions[name] = c
            workspaces[name] = c.rpc("create_workspace", {"p_name": f"Test {name.upper()}"}).execute().data
            _seed(svc, workspaces[name], name)
        yield {"svc": svc, "s": sessions, "ws": workspaces, "users": users}
    finally:
        for ws in workspaces.values():
            svc.table("workspaces").delete().eq("id", ws).execute()
        for uid in users.values():
            svc.auth.admin.delete_user(uid)


@pytest.mark.parametrize("table", DATA_TABLES)
def test_user_reads_only_own_and_demo_rows(env, table):
    a, ws_a, ws_b = env["s"]["a"], env["ws"]["a"], env["ws"]["b"]
    rows = a.table(table).select("workspace_id").execute().data
    seen = {r["workspace_id"] for r in rows}
    assert ws_b not in seen
    assert ws_a in seen
    assert seen <= {ws_a, config.DEMO_WORKSPACE_ID}
    # asking for B's rows explicitly returns nothing
    assert a.table(table).select("*").eq("workspace_id", ws_b).execute().data == []


def test_user_cannot_see_other_workspace_or_members(env):
    a, ws_b = env["s"]["a"], env["ws"]["b"]
    assert a.table("workspaces").select("id").eq("id", ws_b).execute().data == []
    assert a.table("workspace_members").select("*").eq("workspace_id", ws_b).execute().data == []


def test_salt_ref_points_to_vault_not_readable(env):
    a = env["s"]["a"]
    with pytest.raises(Exception):
        a.schema("vault").table("decrypted_secrets").select("*").execute()


def test_user_cannot_update_other_workspace_alert_or_pause(env):
    a, svc, ws_b = env["s"]["a"], env["svc"], env["ws"]["b"]
    a.table("alerts").update({"status": "rejected"}).eq("workspace_id", ws_b).execute()
    a.table("system_state").update({"paused": True}).eq("workspace_id", ws_b).execute()
    assert svc.table("alerts").select("status").eq("workspace_id", ws_b).execute().data[0]["status"] == "pending"
    assert svc.table("system_state").select("paused").eq("workspace_id", ws_b).execute().data[0]["paused"] is False


def test_user_can_update_own_alert_and_pause(env):
    a, svc, ws_a = env["s"]["a"], env["svc"], env["ws"]["a"]
    a.table("system_state").update({"paused": True}).eq("workspace_id", ws_a).execute()
    assert svc.table("system_state").select("paused").eq("workspace_id", ws_a).execute().data[0]["paused"] is True
    a.table("system_state").update({"paused": False}).eq("workspace_id", ws_a).execute()


def test_user_cannot_insert_decision_into_other_workspace(env):
    from postgrest.exceptions import APIError
    a, ws_b = env["s"]["a"], env["ws"]["b"]
    with pytest.raises(APIError):
        a.table("decision_log").insert({"workspace_id": ws_b, "ref_type": "alert", "ref_id": "a1",
                                        "decision": "rejected", "reason": "x"}).execute()
    with pytest.raises(APIError):
        a.rpc("record_decision", {"p_workspace_id": ws_b, "p_ref_type": "alert", "p_ref_id": "a1",
                                  "p_decision": "rejected", "p_reason": "x"}).execute()


def test_record_decision_works_in_own_workspace(env):
    a, ws_a = env["s"]["a"], env["ws"]["a"]
    a.rpc("record_decision", {"p_workspace_id": ws_a, "p_ref_type": "alert", "p_ref_id": "a1",
                              "p_decision": "approved", "p_reason": "synthetic"}).execute()


def test_user_cannot_write_data_tables_directly(env):
    from postgrest.exceptions import APIError
    a, ws_a = env["s"]["a"], env["ws"]["a"]
    with pytest.raises(APIError):
        a.table("tests").insert({"workspace_id": ws_a, "test_id": "x", "name": "x"}).execute()


def test_user_cannot_add_self_to_other_workspace(env):
    from postgrest.exceptions import APIError
    a, ws_b = env["s"]["a"], env["ws"]["b"]
    with pytest.raises(APIError):
        a.table("workspace_members").insert({"workspace_id": ws_b, "user_id": "00000000-0000-0000-0000-000000000000",
                                             "role": "owner"}).execute()
    with pytest.raises(APIError):
        a.rpc("add_member", {"p_workspace_id": ws_b, "p_email": "x@example.com"}).execute()


def test_anon_reads_demo_only_and_cannot_write(env):
    from postgrest.exceptions import APIError
    anon = _client("SUPABASE_TEST_ANON_KEY")
    for table in DATA_TABLES:
        seen = {r["workspace_id"] for r in anon.table(table).select("workspace_id").execute().data}
        assert seen <= {config.DEMO_WORKSPACE_ID}, table
    with pytest.raises(APIError):   # anon has no UPDATE privilege at all: refused, not just filtered
        anon.table("system_state").update({"paused": True}).eq("workspace_id", config.DEMO_WORKSPACE_ID).execute()
    with pytest.raises(APIError):
        anon.table("alerts").update({"status": "approved"}).eq("workspace_id", config.DEMO_WORKSPACE_ID).execute()
    assert env["svc"].table("system_state").select("paused").eq(
        "workspace_id", config.DEMO_WORKSPACE_ID).execute().data[0]["paused"] is False
    with pytest.raises(APIError):
        anon.rpc("create_workspace", {"p_name": "x"}).execute()


def test_signed_in_user_cannot_write_demo(env):
    from postgrest.exceptions import APIError
    a, svc = env["s"]["a"], env["svc"]
    a.table("system_state").update({"paused": True}).eq("workspace_id", config.DEMO_WORKSPACE_ID).execute()
    assert svc.table("system_state").select("paused").eq(
        "workspace_id", config.DEMO_WORKSPACE_ID).execute().data[0]["paused"] is False
    with pytest.raises(APIError):
        a.table("decision_log").insert({"workspace_id": config.DEMO_WORKSPACE_ID, "ref_type": "test",
                                        "ref_id": "test_1", "decision": "approved", "reason": "x"}).execute()


def test_workspace_settings_owner_only_and_validated(env):
    from postgrest.exceptions import APIError
    a, b, svc, ws_a = env["s"]["a"], env["s"]["b"], env["svc"], env["ws"]["a"]
    a.rpc("set_workspace_settings", {"p_workspace_id": ws_a, "p_timezone": "Europe/Paris",
                                     "p_attribution_days": 5}).execute()
    row = svc.table("workspaces").select("timezone,attribution_days").eq("id", ws_a).execute().data[0]
    assert row == {"timezone": "Europe/Paris", "attribution_days": 5}
    for bad in [{"p_timezone": "Mars/Olympus", "p_attribution_days": 3},
                {"p_timezone": "Europe/Paris", "p_attribution_days": 31}]:
        with pytest.raises(APIError):
            a.rpc("set_workspace_settings", {"p_workspace_id": ws_a, **bad}).execute()
    with pytest.raises(APIError):
        b.rpc("set_workspace_settings", {"p_workspace_id": ws_a, "p_timezone": "UTC",
                                         "p_attribution_days": 0}).execute()
    a.rpc("set_workspace_settings", {"p_workspace_id": ws_a, "p_timezone": "Europe/Berlin",
                                     "p_attribution_days": 3}).execute()
