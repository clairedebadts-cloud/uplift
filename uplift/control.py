"""Stop button. Every pipeline entry point calls `paused()` first.

Fail closed: if the state cannot be read, the system is treated as paused.
When paused: no model call, no new alert, no write except the log line "skipped: paused".
"""
from __future__ import annotations

import time

from uplift import config


def log_line(message: str, logfile: str = "pipeline.log") -> None:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.LOG_DIR / logfile, "a") as f:
        f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}\n")


def paused(client, workspace_id: str = config.DEMO_WORKSPACE_ID) -> bool:
    """`client` is a supabase Client (or a test double with the same table().select() API).
    The pause switch is per workspace; a workspace without a system_state row counts as paused."""
    try:
        res = client.table("system_state").select("paused").eq("workspace_id", workspace_id).execute()
        rows = res.data or []
        is_paused = bool(rows[0]["paused"]) if rows else True
    except Exception as exc:  # fail closed
        log_line(f"system_state unreadable ({type(exc).__name__}); treating as paused")
        is_paused = True
    if is_paused:
        log_line(f"skipped: paused (workspace {workspace_id})")
    return is_paused
