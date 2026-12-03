"""Live tests (staging only) for data sources, Vault and the upload bucket.
The Klaviyo key used here is synthetic and is never sent to Klaviyo."""
from __future__ import annotations

import os
import secrets

import pytest
from postgrest.exceptions import APIError

from tests.test_tenancy_live import env, pytestmark  # noqa: F401  (shared fixture and skip marker)

FAKE_KEY = "pk_synthetic_" + secrets.token_hex(8)
SAFE_COLS = "id,workspace_id,kind,status,last_sync_at,counts,fields_pulled,notes,key_last4,settings"


def _store(env, who: str, key: str = FAKE_KEY):
    return env["svc"].rpc("store_klaviyo_key", {"p_workspace_id": env["ws"][who], "p_user_id": env["users"][who],
                                                "p_key": key}).execute().data


def test_key_is_write_only_for_users(env):
    assert _store(env, "a") == FAKE_KEY[-4:]
    a, ws_a = env["s"]["a"], env["ws"]["a"]
    row = a.table("data_sources").select(SAFE_COLS).eq("workspace_id", ws_a).eq("kind", "klaviyo").execute().data[0]
    assert row["status"] == "connected" and row["key_last4"] == FAKE_KEY[-4:]
    assert FAKE_KEY not in str(row)
    with pytest.raises(APIError):   # the Vault reference column is not selectable
        a.table("data_sources").select("vault_secret_id").execute()
    with pytest.raises(APIError):   # nor via select=*
        a.table("data_sources").select("*").execute()


@pytest.mark.parametrize("fn,args", [
    ("get_workspace_secrets", lambda e: {"p_workspace_id": e["ws"]["a"]}),
    ("store_klaviyo_key", lambda e: {"p_workspace_id": e["ws"]["a"], "p_user_id": e["users"]["a"], "p_key": "x" * 12}),
])
def test_secret_rpcs_are_service_role_only(env, fn, args):
    with pytest.raises(APIError):
        env["s"]["a"].rpc(fn, args(env)).execute()
    with pytest.raises(APIError):
        env["s"]["b"].rpc(fn, args(env)).execute()


def test_service_cannot_store_key_for_non_owner(env):
    with pytest.raises(APIError):
        env["svc"].rpc("store_klaviyo_key", {"p_workspace_id": env["ws"]["b"], "p_user_id": env["users"]["a"],
                                             "p_key": FAKE_KEY}).execute()


def test_worker_gets_salt_and_key_per_workspace(env):
    _store(env, "a")
    sa = env["svc"].rpc("get_workspace_secrets", {"p_workspace_id": env["ws"]["a"]}).execute().data[0]
    sb = env["svc"].rpc("get_workspace_secrets", {"p_workspace_id": env["ws"]["b"]}).execute().data[0]
    assert len(sa["salt"]) == 64 and sa["salt"] != sb["salt"]
    assert sa["klaviyo_key"] == FAKE_KEY and sb["klaviyo_key"] is None


def test_other_workspace_source_invisible(env):
    _store(env, "a")
    rows = env["s"]["b"].table("data_sources").select(SAFE_COLS).eq("workspace_id", env["ws"]["a"]).execute().data
    assert rows == []


def test_upload_only_into_own_folder_and_never_readable(env):
    a, svc, ws_a, ws_b = env["s"]["a"], env["svc"], env["ws"]["a"], env["ws"]["b"]
    data = b"customer_id,email\n"  # header only, synthetic
    a.storage.from_("uploads").upload(f"{ws_a}/t.csv", data, {"content-type": "text/csv"})
    try:
        with pytest.raises(Exception):
            a.storage.from_("uploads").upload(f"{ws_b}/t.csv", data, {"content-type": "text/csv"})
        with pytest.raises(Exception):
            a.storage.from_("uploads").download(f"{ws_a}/t.csv")
        assert a.storage.from_("uploads").list(ws_a) == []
    finally:
        svc.storage.from_("uploads").remove([f"{ws_a}/t.csv", f"{ws_b}/t.csv"])


def test_delete_workspace_removes_vault_secrets(env):
    import psycopg
    a, svc = env["s"]["a"], env["svc"]
    ws = a.rpc("create_workspace", {"p_name": "to delete"}).execute().data
    svc.rpc("store_klaviyo_key", {"p_workspace_id": ws, "p_user_id": env["users"]["a"], "p_key": FAKE_KEY}).execute()
    with psycopg.connect(os.environ["SUPABASE_TEST_DB_URL"]) as conn:
        ids = conn.execute("select salt_ref from public.workspaces where id = %s union all "
                           "select vault_secret_id from public.data_sources where workspace_id = %s",
                           (ws, ws)).fetchall()
        ids = [r[0] for r in ids]
        assert len(ids) == 2
        a.rpc("delete_workspace", {"p_workspace_id": ws}).execute()
        left = conn.execute("select count(*) from vault.secrets where id = any(%s)", (ids,)).fetchone()[0]
        assert left == 0
        assert conn.execute("select count(*) from public.workspaces where id = %s", (ws,)).fetchone()[0] == 0


def test_any_workspace_delete_removes_its_vault_secrets(env):
    """A direct service-role delete (not delete_workspace) must not leave secrets behind."""
    import psycopg
    a, svc = env["s"]["a"], env["svc"]
    ws = a.rpc("create_workspace", {"p_name": "direct delete"}).execute().data
    svc.rpc("store_klaviyo_key", {"p_workspace_id": ws, "p_user_id": env["users"]["a"], "p_key": FAKE_KEY}).execute()
    with psycopg.connect(os.environ["SUPABASE_TEST_DB_URL"]) as conn:
        ids = [r[0] for r in conn.execute(
            "select salt_ref from public.workspaces where id = %s union all "
            "select vault_secret_id from public.data_sources where workspace_id = %s", (ws, ws)).fetchall()]
        assert len(ids) == 2
        svc.table("workspaces").delete().eq("id", ws).execute()
        assert conn.execute("select count(*) from vault.secrets where id = any(%s)", (ids,)).fetchone()[0] == 0


def test_disconnect_removes_key_from_vault(env):
    import psycopg
    _store(env, "a")
    with psycopg.connect(os.environ["SUPABASE_TEST_DB_URL"]) as conn:
        sid = conn.execute("select vault_secret_id from public.data_sources where workspace_id = %s "
                           "and kind = 'klaviyo'", (env["ws"]["a"],)).fetchone()[0]
        env["s"]["a"].rpc("disconnect_klaviyo", {"p_workspace_id": env["ws"]["a"]}).execute()
        assert conn.execute("select count(*) from vault.secrets where id = %s", (sid,)).fetchone()[0] == 0
    row = env["s"]["a"].table("data_sources").select("status,key_last4").eq(
        "workspace_id", env["ws"]["a"]).eq("kind", "klaviyo").execute().data[0]
    assert row == {"status": "not_connected", "key_last4": None}
