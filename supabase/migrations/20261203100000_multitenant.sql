-- Migration 004: multi-tenant workspaces and row level security. Idempotent where practical.
-- Applies on top of schema.sql + migrations 002 and 003.
--
-- Every data table gets workspace_id. A user reads and writes only rows of workspaces they belong
-- to. The existing data moves into a read-only "Demo" workspace that anyone (anon included) may read.
-- Writes from the worker use the service role (bypasses RLS) and always set workspace_id.

create extension if not exists pgcrypto with schema extensions;
create extension if not exists supabase_vault with schema vault;

-- ---- Workspaces -----------------------------------------------------------------
create table if not exists public.workspaces (
  id         uuid primary key default gen_random_uuid(),
  name       text not null check (length(name) between 1 and 100),
  created_at timestamptz not null default now(),
  salt_ref   uuid,                      -- vault.secrets id of the per-workspace token salt
  is_demo    boolean not null default false,
  -- local calendar days for the analysis window and conversion attribution (IANA name)
  timezone   text not null default 'Europe/Berlin',
  -- an order counts for an email received up to this many calendar days before it (0 = same day)
  attribution_days integer not null default 3 check (attribution_days between 0 and 30)
);
alter table public.workspaces add column if not exists timezone text not null default 'Europe/Berlin';
alter table public.workspaces add column if not exists attribution_days integer not null default 3
  check (attribution_days between 0 and 30);
create unique index if not exists workspaces_one_demo on public.workspaces (is_demo) where is_demo;

create table if not exists public.workspace_members (
  workspace_id uuid not null references public.workspaces(id) on delete cascade,
  user_id      uuid not null references auth.users(id) on delete cascade,
  role         text not null check (role in ('owner', 'member')),
  created_at   timestamptz not null default now(),
  primary key (workspace_id, user_id)
);
create index if not exists workspace_members_user on public.workspace_members (user_id);

-- Fixed id so code and docs can refer to the Demo workspace (config.DEMO_WORKSPACE_ID).
insert into public.workspaces (id, name, is_demo)
values ('00000000-0000-4000-8000-00000000de00', 'Demo', true)
on conflict (id) do nothing;

-- ---- Helper functions (security definer: they read membership without recursing into RLS) ---
create or replace function public.is_member(ws uuid) returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from public.workspace_members m
                 where m.workspace_id = ws and m.user_id = auth.uid());
$$;

create or replace function public.is_owner(ws uuid) returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from public.workspace_members m
                 where m.workspace_id = ws and m.user_id = auth.uid() and m.role = 'owner');
$$;

create or replace function public.is_demo(ws uuid) returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from public.workspaces w where w.id = ws and w.is_demo);
$$;

-- read: members, or anyone for the Demo workspace
create or replace function public.can_read(ws uuid) returns boolean
language sql stable security definer set search_path = public as $$
  select public.is_member(ws) or public.is_demo(ws);
$$;

-- write (the narrow front-end writes): members of a non-demo workspace
create or replace function public.can_write(ws uuid) returns boolean
language sql stable security definer set search_path = public as $$
  select public.is_member(ws) and not public.is_demo(ws);
$$;

revoke all on function public.is_member(uuid), public.is_owner(uuid), public.is_demo(uuid),
                       public.can_read(uuid), public.can_write(uuid) from public;
grant execute on function public.is_member(uuid), public.is_owner(uuid), public.is_demo(uuid),
                          public.can_read(uuid), public.can_write(uuid) to anon, authenticated;

-- ---- Drop every old front-end policy first (some reference system_state.id, dropped below) ---
do $$
declare p record;
begin
  for p in select policyname, tablename from pg_policies where schemaname = 'public' loop
    execute format('drop policy %I on public.%I', p.policyname, p.tablename);
  end loop;
end $$;

-- ---- Add workspace_id to every data table and backfill with the Demo workspace ------------
do $$
declare t text;
begin
  foreach t in array array['tests','test_daily','test_breakdown','privacy_report','sample_preview',
                           'theme_daily','alerts','decision_log','company_context','system_state']
  loop
    execute format('alter table public.%I add column if not exists workspace_id uuid '
                   'references public.workspaces(id) on delete cascade', t);
    execute format('update public.%I set workspace_id = %L where workspace_id is null',
                   t, '00000000-0000-4000-8000-00000000de00');
    execute format('alter table public.%I alter column workspace_id set not null', t);
  end loop;
end $$;

-- eval_results: global eval rows keep workspace_id null
alter table public.eval_results add column if not exists workspace_id uuid
  references public.workspaces(id) on delete cascade;

-- ---- Primary keys include workspace_id ------------------------------------------------
alter table public.test_daily     drop constraint if exists test_daily_test_id_fkey;
alter table public.test_breakdown drop constraint if exists test_breakdown_test_id_fkey;
alter table public.test_daily     drop constraint if exists test_daily_ws_test_fkey;
alter table public.test_breakdown drop constraint if exists test_breakdown_ws_test_fkey;

alter table public.tests           drop constraint if exists tests_pkey;
alter table public.tests           add primary key (workspace_id, test_id);
alter table public.test_daily      drop constraint if exists test_daily_pkey;
alter table public.test_daily      add primary key (workspace_id, test_id, day);
alter table public.test_breakdown  drop constraint if exists test_breakdown_pkey;
alter table public.test_breakdown  add primary key (workspace_id, test_id, account_type);
alter table public.privacy_report  drop constraint if exists privacy_report_pkey;
alter table public.privacy_report  add primary key (workspace_id, field);
alter table public.sample_preview  drop constraint if exists sample_preview_pkey;
alter table public.sample_preview  add primary key (workspace_id, row_no);
alter table public.theme_daily     drop constraint if exists theme_daily_pkey;
alter table public.theme_daily     add primary key (workspace_id, day, theme);
alter table public.alerts          drop constraint if exists alerts_pkey;
alter table public.alerts          add primary key (workspace_id, alert_id);
alter table public.company_context drop constraint if exists company_context_pkey;
alter table public.company_context add primary key (workspace_id, key);

alter table public.test_daily add constraint test_daily_ws_test_fkey
  foreign key (workspace_id, test_id) references public.tests(workspace_id, test_id) on delete cascade;
alter table public.test_breakdown add constraint test_breakdown_ws_test_fkey
  foreign key (workspace_id, test_id) references public.tests(workspace_id, test_id) on delete cascade;

create index if not exists decision_log_ws on public.decision_log (workspace_id, decided_at desc);

-- eval_results: unique per (workspace, model, dataset); null workspace = global eval row
alter table public.eval_results drop constraint if exists eval_results_pkey;
alter table public.eval_results drop constraint if exists eval_results_ws_model_dataset;
alter table public.eval_results add constraint eval_results_ws_model_dataset
  unique nulls not distinct (workspace_id, model, dataset);

-- system_state: one row per workspace (the single id=1 row becomes the Demo row)
alter table public.system_state drop constraint if exists system_state_pkey;
alter table public.system_state drop constraint if exists system_state_id_check;
alter table public.system_state drop column if exists id;
alter table public.system_state add primary key (workspace_id);

-- ---- Row level security -----------------------------------------------------------
-- Start from zero for the front-end roles: no policies (dropped above), no privileges, then
-- grant narrowly.
do $$
declare t text;
begin
  foreach t in array array['tests','test_daily','test_breakdown','privacy_report','sample_preview',
                           'theme_daily','alerts','decision_log','company_context','system_state',
                           'eval_results','judge_results','workspaces','workspace_members']
  loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on public.%I from anon, authenticated', t);
    execute format('grant select on public.%I to anon, authenticated', t);
  end loop;
end $$;

-- select: members, or anyone for the Demo workspace
do $$
declare t text;
begin
  foreach t in array array['tests','test_daily','test_breakdown','privacy_report','sample_preview',
                           'theme_daily','alerts','decision_log','company_context','system_state']
  loop
    execute format('create policy ws_select on public.%I for select to anon, authenticated '
                   'using (public.can_read(workspace_id))', t);
  end loop;
end $$;

create policy ws_select on public.eval_results for select to anon, authenticated
  using (workspace_id is null or public.can_read(workspace_id));
create policy global_select on public.judge_results for select to anon, authenticated using (true);

create policy ws_select on public.workspaces for select to anon, authenticated
  using (public.can_read(id));
create policy ws_select on public.workspace_members for select to authenticated
  using (user_id = auth.uid() or public.is_member(workspace_id));

-- Narrow writes, authenticated members of a non-demo workspace only.
-- alerts: only the status column
grant update (status) on public.alerts to authenticated;
create policy ws_update_status on public.alerts for update to authenticated
  using (public.can_write(workspace_id))
  with check (public.can_write(workspace_id) and status in ('pending', 'approved', 'rejected'));

-- system_state: only the stop-button columns
grant update (paused, paused_by_note) on public.system_state to authenticated;
create policy ws_update_paused on public.system_state for update to authenticated
  using (public.can_write(workspace_id)) with check (public.can_write(workspace_id));

-- decision_log: insert only (append-only memory of human decisions)
grant insert (workspace_id, ref_type, ref_id, decision, reason) on public.decision_log to authenticated;
create policy ws_insert on public.decision_log for insert to authenticated
  with check (public.can_write(workspace_id)
              and decision in ('approved', 'rejected') and ref_type in ('alert', 'test'));

-- ---- record_decision: now per workspace and members only ---------------------------
drop function if exists public.record_decision(text, text, text, text);
create or replace function public.record_decision(p_workspace_id uuid, p_ref_type text, p_ref_id text,
                                                  p_decision text, p_reason text)
returns void
language plpgsql security definer set search_path = public as $$
begin
  if not public.can_write(p_workspace_id) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  if p_decision not in ('approved', 'rejected') then
    raise exception 'decision must be approved or rejected';
  end if;
  if p_ref_type = 'alert' then
    update public.alerts set status = p_decision
     where workspace_id = p_workspace_id and alert_id = p_ref_id;
    if not found then raise exception 'unknown alert %', p_ref_id; end if;
  elsif p_ref_type = 'test' then
    if not exists (select 1 from public.tests
                    where workspace_id = p_workspace_id and test_id = p_ref_id) then
      raise exception 'unknown test %', p_ref_id;
    end if;
  else
    raise exception 'ref_type must be alert or test';
  end if;
  insert into public.decision_log (workspace_id, ref_type, ref_id, decision, reason)
  values (p_workspace_id, p_ref_type, p_ref_id, p_decision, left(p_reason, 1000));
end $$;
revoke all on function public.record_decision(uuid, text, text, text, text) from public, anon;
grant execute on function public.record_decision(uuid, text, text, text, text) to authenticated;

-- ---- Workspace lifecycle RPCs ---------------------------------------------------------
-- create_workspace: caller becomes owner; a random 32-byte salt is stored in Vault (never in a
-- table); the workspace starts unpaused.
create or replace function public.create_workspace(p_name text) returns uuid
language plpgsql security definer set search_path = public, extensions as $$
declare ws uuid := gen_random_uuid(); sref uuid;
begin
  if auth.uid() is null then raise exception 'sign in first' using errcode = '42501'; end if;
  sref := vault.create_secret(encode(extensions.gen_random_bytes(32), 'hex'),
                              'uplift_salt_' || ws::text, 'Uplift per-workspace token salt');
  insert into public.workspaces (id, name, salt_ref) values (ws, p_name, sref);
  insert into public.workspace_members (workspace_id, user_id, role) values (ws, auth.uid(), 'owner');
  insert into public.system_state (workspace_id, paused) values (ws, false);
  return ws;
end $$;
revoke all on function public.create_workspace(text) from public, anon;
grant execute on function public.create_workspace(text) to authenticated;

-- add_member: owner only, by the email of an existing Uplift user
create or replace function public.add_member(p_workspace_id uuid, p_email text) returns void
language plpgsql security definer set search_path = public as $$
declare uid uuid;
begin
  if not public.is_owner(p_workspace_id) or public.is_demo(p_workspace_id) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  select id into uid from auth.users where lower(email) = lower(p_email);
  if uid is null then raise exception 'no Uplift account for that email'; end if;
  insert into public.workspace_members (workspace_id, user_id, role)
  values (p_workspace_id, uid, 'member') on conflict do nothing;
end $$;
revoke all on function public.add_member(uuid, text) from public, anon;
grant execute on function public.add_member(uuid, text) to authenticated;

-- delete_workspace: owner only. Removes the Vault salt, then all rows (on delete cascade).
-- Redefined in migration 005 to also remove data source secrets.
create or replace function public.delete_workspace(p_workspace_id uuid) returns void
language plpgsql security definer set search_path = public as $$
declare sref uuid;
begin
  if not public.is_owner(p_workspace_id) or public.is_demo(p_workspace_id) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  select salt_ref into sref from public.workspaces where id = p_workspace_id;
  delete from public.workspaces where id = p_workspace_id;
  if sref is not null then delete from vault.secrets where id = sref; end if;
end $$;
revoke all on function public.delete_workspace(uuid) from public, anon;
grant execute on function public.delete_workspace(uuid) to authenticated;

-- set_workspace_settings: owner only. The time zone must be a name Postgres knows (IANA).
create or replace function public.set_workspace_settings(p_workspace_id uuid, p_timezone text,
                                                         p_attribution_days integer) returns void
language plpgsql security definer set search_path = public as $$
begin
  if not public.is_owner(p_workspace_id) or public.is_demo(p_workspace_id) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  if not exists (select 1 from pg_timezone_names where name = p_timezone) then
    raise exception 'unknown time zone';
  end if;
  if p_attribution_days is null or p_attribution_days not between 0 and 30 then
    raise exception 'attribution window must be 0 to 30 days';
  end if;
  update public.workspaces set timezone = p_timezone, attribution_days = p_attribution_days
   where id = p_workspace_id;
end $$;
revoke all on function public.set_workspace_settings(uuid, text, integer) from public, anon;
grant execute on function public.set_workspace_settings(uuid, text, integer) to authenticated;
