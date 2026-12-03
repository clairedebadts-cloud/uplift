"""Apply supabase/schema.sql and supabase/migrations/*.sql to the STAGING project only.

Run: .venv/bin/python scripts/apply_migrations.py

- Connects with SUPABASE_TEST_DB_URL from .env (loaded by python-dotenv). There is no option to
  target production: production migrations are applied by a human in the SQL editor.
- Each file runs once, in a transaction, and is recorded in public.uplift_migrations.
- Prints file names only, never connection strings.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from uplift import config  # noqa: E402  (loads .env)

FILES = [ROOT / "supabase" / "schema.sql"] + sorted((ROOT / "supabase" / "migrations").glob("*.sql"))


def apply(db_url: str) -> list[str]:
    import psycopg
    applied_now = []
    with psycopg.connect(db_url, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute("create table if not exists public.uplift_migrations "
                        "(name text primary key, applied_at timestamptz not null default now())")
            cur.execute("alter table public.uplift_migrations enable row level security")
            cur.execute("revoke all on public.uplift_migrations from anon, authenticated")
            conn.commit()
            cur.execute("select name from public.uplift_migrations")
            done = {r[0] for r in cur.fetchall()}
        for f in FILES:
            if f.name in done:
                continue
            with conn.cursor() as cur:
                cur.execute(f.read_text())
                cur.execute("insert into public.uplift_migrations (name) values (%s)", (f.name,))
            conn.commit()
            applied_now.append(f.name)
    return applied_now


def main() -> None:
    url = config.env("SUPABASE_TEST_DB_URL")
    prod = (config.os.getenv("SUPABASE_URL") or "").split("//")[-1].split(".")[0]
    if prod and prod in url:
        raise SystemExit("SUPABASE_TEST_DB_URL points at the production project; refusing")
    for name in apply(url):
        print(f"applied {name}")
    print("staging schema up to date")


if __name__ == "__main__":
    main()
