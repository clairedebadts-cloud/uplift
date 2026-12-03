-- Migration 006: jobs queue for the worker, "Sync now" and the daily schedule.
-- The worker (service role) claims one queued job at a time. Users can only read their
-- workspace's jobs and request a sync through request_sync. error never holds personal data:
-- it is a category plus a fixed message written by the worker.

create table if not exists public.jobs (
  id           bigint generated always as identity primary key,
  workspace_id uuid not null references public.workspaces(id) on delete cascade,
  kind         text not null default 'sync' check (kind in ('sync', 'publish')),
  status       text not null default 'queued'
               check (status in ('queued', 'running', 'done', 'skipped', 'failed')),
  requested_by uuid references auth.users(id) on delete set null,   -- null for the daily schedule
  created_at   timestamptz not null default now(),
  started_at   timestamptz,
  finished_at  timestamptz,
  error        text check (error is null or length(error) <= 300)
);
create index if not exists jobs_queue on public.jobs (status, created_at);
create index if not exists jobs_ws on public.jobs (workspace_id, created_at desc);

alter table public.jobs enable row level security;
revoke all on public.jobs from anon, authenticated;
grant select on public.jobs to anon, authenticated;
drop policy if exists ws_select on public.jobs;
create policy ws_select on public.jobs for select to anon, authenticated
  using (public.can_read(workspace_id));

-- "Sync now": members of a non-demo workspace with a connected source. At most one queued or
-- running job per workspace; a second click returns the existing job.
create or replace function public.request_sync(p_workspace_id uuid) returns bigint
language plpgsql security definer set search_path = public as $$
declare jid bigint;
begin
  if not public.can_write(p_workspace_id) then raise exception 'not allowed' using errcode = '42501'; end if;
  if not exists (select 1 from public.data_sources
                  where workspace_id = p_workspace_id and status in ('connected', 'ok', 'error')) then
    raise exception 'connect Klaviyo or enable CSV upload first';
  end if;
  perform pg_advisory_xact_lock(hashtext(p_workspace_id::text));
  select id into jid from public.jobs
   where workspace_id = p_workspace_id and status in ('queued', 'running') limit 1;
  if jid is null then
    insert into public.jobs (workspace_id, kind, requested_by)
    values (p_workspace_id, 'sync', auth.uid()) returning id into jid;
  end if;
  return jid;
end $$;
revoke all on function public.request_sync(uuid) from public, anon;
grant execute on function public.request_sync(uuid) to authenticated;

-- Worker only: fail jobs stuck in running for over 2 hours, then claim the oldest queued job.
create or replace function public.claim_job() returns setof public.jobs
language plpgsql security definer set search_path = public as $$
begin
  update public.jobs set status = 'failed', finished_at = now(), error = 'timeout: worker stopped'
   where status = 'running' and started_at < now() - interval '2 hours';
  return query
  update public.jobs set status = 'running', started_at = now()
   where id = (select id from public.jobs where status = 'queued'
                order by created_at for update skip locked limit 1)
  returning *;
end $$;
revoke all on function public.claim_job() from public, anon, authenticated;
grant execute on function public.claim_job() to service_role;

-- Daily schedule, 03:00 UTC: one sync job per workspace with a connected source.
create extension if not exists pg_cron with schema pg_catalog;
select cron.schedule('uplift-daily-sync', '0 3 * * *', $cron$
  insert into public.jobs (workspace_id, kind)
  select distinct d.workspace_id, 'sync'
    from public.data_sources d join public.workspaces w on w.id = d.workspace_id
   where d.status in ('connected', 'ok', 'error') and not w.is_demo
     and not exists (select 1 from public.jobs j
                      where j.workspace_id = d.workspace_id and j.status in ('queued', 'running'));
$cron$);
