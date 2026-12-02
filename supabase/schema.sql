-- Uplift schema. Run once in the Supabase SQL editor (project region: Frankfurt, EU).
-- Only cleaned aggregates and 5 labelled synthetic preview rows are stored here.
-- Writes come from publish.py with the service role key (local only).
-- anon (the Lovable front end) may SELECT everything and may UPDATE only alerts.status.

create table if not exists public.tests (
  test_id                text primary key,
  name                   text not null,
  description            text,
  baseline_rate          double precision,
  min_uplift             double precision,
  required_n_per_variant integer,
  days_needed            integer,
  updated_at             timestamptz not null default now()
);

create table if not exists public.test_daily (
  test_id           text not null references public.tests(test_id) on delete cascade,
  day               integer not null,
  users_a           integer,
  conv_a            integer,
  users_b           integer,
  conv_b            integer,
  uplift_pct        double precision,
  p_value           double precision,
  conditional_power double precision,
  winner            text check (winner in ('A', 'B')),
  verdict           text check (verdict in ('KEEP RUNNING', 'WINNER', 'DEAD END')),
  explanation       text,
  primary key (test_id, day)
);

-- Private vs business view of each test. Descriptive only: the overall verdict decides.
create table if not exists public.test_breakdown (
  test_id         text not null references public.tests(test_id) on delete cascade,
  account_type    text not null check (account_type in ('private', 'business')),
  day             integer,
  users_a         integer,
  conv_a          integer,
  users_b         integer,
  conv_b          integer,
  uplift_pct      double precision,
  p_value         double precision,
  segment_verdict text,
  decides         boolean not null default false check (not decides),
  note            text,
  primary key (test_id, account_type)
);

create table if not exists public.privacy_report (
  field         text primary key,
  removed_count integer not null,
  action        text  -- tokenised | reduced to city | scrubbed
);

create table if not exists public.sample_preview (
  row_no    integer primary key,
  raw       jsonb not null,
  clean     jsonb not null,
  synthetic boolean not null default true check (synthetic)
);

create table if not exists public.theme_daily (
  day   integer not null,
  theme text not null,
  count integer not null,
  share double precision not null,
  primary key (day, theme)
);

create table if not exists public.alerts (
  alert_id         text primary key,
  day_triggered    integer,
  behaviour        text not null,
  account_type     text check (account_type in ('private', 'business')),
  users_affected   integer,
  baseline_share   double precision,
  recent_share     double precision,
  p_value          double precision,
  min_users_needed integer,
  proposal         text,
  status           text not null default 'pending'
                   check (status in ('pending', 'approved', 'rejected'))
);

create table if not exists public.eval_results (
  model             text primary key,
  provider          text not null,
  accuracy          double precision,
  macro_f1          double precision,
  cost_per_1k_usd   double precision,
  median_latency_ms double precision,
  pii_leaks         integer,
  first_detection_day integer,
  monthly_cost_usd_50k double precision
);

create table if not exists public.judge_results (
  model          text not null,
  prompt_version text not null,
  criterion      text not null,
  avg_score      double precision,
  n_items        integer,
  primary key (model, prompt_version, criterion)
);

-- Columns added after the first run (idempotent)
alter table public.test_daily add column if not exists winner text check (winner in ('A', 'B'));
alter table public.privacy_report add column if not exists action text;
alter table public.alerts add column if not exists account_type text check (account_type in ('private', 'business'));
alter table public.eval_results add column if not exists first_detection_day integer;
alter table public.eval_results add column if not exists monthly_cost_usd_50k double precision;

-- ---- Row level security -----------------------------------------------------
do $$
declare t text;
begin
  foreach t in array array['tests','test_daily','test_breakdown','privacy_report','sample_preview',
                           'theme_daily','alerts','eval_results','judge_results']
  loop
    execute format('alter table public.%I enable row level security', t);
    execute format('drop policy if exists anon_select on public.%I', t);
    execute format('create policy anon_select on public.%I for select to anon, authenticated using (true)', t);
    -- defence in depth: front-end roles get read-only privileges
    execute format('revoke insert, update, delete, truncate on public.%I from anon, authenticated', t);
    execute format('grant select on public.%I to anon, authenticated', t);
  end loop;
end $$;

-- alerts: a human approves or rejects; anon may change only the status column.
drop policy if exists anon_update_status on public.alerts;
create policy anon_update_status on public.alerts
  for update to anon, authenticated
  using (true)
  with check (status in ('pending', 'approved', 'rejected'));
grant update (status) on public.alerts to anon, authenticated;

-- ---- Stop button --------------------------------------------------------------
-- Single row. publish.py and every edge function read it first: if paused, no model call,
-- no new alert and no write except the log line "skipped: paused".
create table if not exists public.system_state (
  id             integer primary key default 1 check (id = 1),
  paused         boolean not null default false,
  paused_at      timestamptz,
  paused_by_note text
);
insert into public.system_state (id, paused) values (1, false) on conflict (id) do nothing;

create or replace function public.system_state_stamp() returns trigger
language plpgsql as $$
begin
  if new.paused is distinct from old.paused then
    new.paused_at := case when new.paused then now() else null end;
  end if;
  return new;
end $$;
drop trigger if exists system_state_stamp on public.system_state;
create trigger system_state_stamp before update on public.system_state
  for each row execute function public.system_state_stamp();

alter table public.system_state enable row level security;
drop policy if exists anon_select on public.system_state;
create policy anon_select on public.system_state for select to anon, authenticated using (true);
drop policy if exists anon_update_paused on public.system_state;
create policy anon_update_paused on public.system_state for update to anon, authenticated
  using (id = 1) with check (id = 1);
revoke insert, update, delete, truncate on public.system_state from anon, authenticated;
grant select on public.system_state to anon, authenticated;
grant update (paused) on public.system_state to anon, authenticated;

-- ---- Decision memory: a human approves or rejects, with a reason ----------------
-- Decisions are stored only; they are not fed back to models, and no model writes them.
create table if not exists public.decision_log (
  id         bigint generated always as identity primary key,
  ref_type   text not null check (ref_type in ('alert', 'test')),
  ref_id     text not null,
  decision   text not null check (decision in ('approved', 'rejected')),
  reason     text,
  decided_at timestamptz not null default now()
);

alter table public.decision_log enable row level security;
drop policy if exists anon_select on public.decision_log;
create policy anon_select on public.decision_log for select to anon, authenticated using (true);
revoke insert, update, delete, truncate on public.decision_log from anon, authenticated;
grant select on public.decision_log to anon, authenticated;

-- The front end records a decision through this function only: it sets alerts.status for
-- alerts and appends to decision_log in one transaction. Decisions are append-only.
create or replace function public.record_decision(p_ref_type text, p_ref_id text,
                                                  p_decision text, p_reason text)
returns void
language plpgsql security definer set search_path = public as $$
begin
  if p_decision not in ('approved', 'rejected') then
    raise exception 'decision must be approved or rejected';
  end if;
  if p_ref_type = 'alert' then
    update public.alerts set status = p_decision where alert_id = p_ref_id;
    if not found then raise exception 'unknown alert %', p_ref_id; end if;
  elsif p_ref_type = 'test' then
    if not exists (select 1 from public.tests where test_id = p_ref_id) then
      raise exception 'unknown test %', p_ref_id;
    end if;
  else
    raise exception 'ref_type must be alert or test';
  end if;
  insert into public.decision_log (ref_type, ref_id, decision, reason)
  values (p_ref_type, p_ref_id, p_decision, left(p_reason, 1000));
end $$;
revoke all on function public.record_decision(text, text, text, text) from public;
grant execute on function public.record_decision(text, text, text, text) to anon, authenticated;
