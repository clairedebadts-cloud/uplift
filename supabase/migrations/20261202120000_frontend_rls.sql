-- Migration 002: front-end needs. Idempotent. Applies on top of supabase/schema.sql.

-- 1. Company context (synthetic), read-only for the front end
create table if not exists public.company_context (
  key   text primary key,
  value text not null
);
alter table public.company_context enable row level security;
drop policy if exists anon_select on public.company_context;
create policy anon_select on public.company_context for select to anon, authenticated using (true);

-- 2. Which company goal a proposal supports (from Kimi's proposal, validated in publish.py)
alter table public.alerts add column if not exists supported_goal text;

-- 3. Write access for anon and authenticated. Nothing else is writable.
do $$
declare t text;
begin
  for t in select tablename from pg_tables where schemaname = 'public'
  loop
    execute format('revoke insert, update, delete, truncate on public.%I from anon, authenticated', t);
    execute format('grant select on public.%I to anon, authenticated', t);
  end loop;
end $$;

-- decision_log: insert only (append-only memory of human decisions)
grant insert (ref_type, ref_id, decision, reason) on public.decision_log to anon, authenticated;
drop policy if exists anon_insert on public.decision_log;
create policy anon_insert on public.decision_log for insert to anon, authenticated
  with check (decision in ('approved', 'rejected') and ref_type in ('alert', 'test'));

-- system_state: only the stop-button columns
grant update (paused, paused_at, paused_by_note) on public.system_state to anon, authenticated;
drop policy if exists anon_update_paused on public.system_state;
create policy anon_update_paused on public.system_state for update to anon, authenticated
  using (id = 1) with check (id = 1);

-- alerts: only status
grant update (status) on public.alerts to anon, authenticated;
drop policy if exists anon_update_status on public.alerts;
create policy anon_update_status on public.alerts for update to anon, authenticated
  using (true) with check (status in ('pending', 'approved', 'rejected'));
