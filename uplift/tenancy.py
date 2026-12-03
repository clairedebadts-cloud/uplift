"""Tenant-safe writes with the service role key.

The service role bypasses row level security, so the worker must never write a row without a
workspace. Every write and every read the pipeline does against a data table goes through
WorkspaceWriter: it sets workspace_id on each row, adds workspace_id to every conflict key and
filters every read by workspace_id. A row that already names another workspace is refused.
"""
from __future__ import annotations

import uuid

# Conflict keys per table, without workspace_id (it is always prepended).
CONFLICT = {
    "tests": "test_id",
    "test_daily": "test_id,day",
    "test_breakdown": "test_id,account_type",
    "privacy_report": "field",
    "sample_preview": "row_no",
    "theme_daily": "day,theme",
    "alerts": "alert_id",
    "company_context": "key",
}


class CrossWorkspaceWrite(RuntimeError):
    """A row carried a workspace_id different from the writer's workspace."""


class WorkspaceWriter:
    def __init__(self, client, workspace_id: str):
        uuid.UUID(str(workspace_id))  # must be a real workspace id, never empty
        self.client = client
        self.workspace_id = str(workspace_id)

    def rows(self, rows: list[dict]) -> list[dict]:
        out = []
        for r in rows:
            ws = r.get("workspace_id")
            if ws is not None and str(ws) != self.workspace_id:
                raise CrossWorkspaceWrite("row belongs to another workspace")
            out.append({**r, "workspace_id": self.workspace_id})
        return out

    def upsert(self, table: str, rows: list[dict]):
        if not rows:
            return None
        on_conflict = "workspace_id," + CONFLICT[table]
        return self.client.table(table).upsert(self.rows(rows), on_conflict=on_conflict).execute()

    def select(self, table: str, columns: str) -> list[dict]:
        res = self.client.table(table).select(columns).eq("workspace_id", self.workspace_id).execute()
        return res.data or []
