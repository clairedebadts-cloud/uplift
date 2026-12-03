-- Migration 005: data sources per workspace, Klaviyo keys in Vault, private CSV upload bucket.
--
-- Klaviyo keys: write-only from the app. The edge function connect-klaviyo validates the key and
-- calls store_klaviyo_key with the service role. The key lives only in vault.secrets; the table
-- keeps the Vault reference (never readable by users) and the last 4 characters.

create table if not exists public.data_sources (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references public.workspaces(id) on delete cascade,
  kind            text not null check (kind in ('csv', 'klaviyo')),
  status          text not null default 'not_connected'
                  check (status in ('not_connected', 'connected', 'syncing', 'ok', 'error')),
  last_sync_at    timestamptz,               -- end of the last successful pull (incremental cursor)
  counts          jsonb not null default '{}'::jsonb,    -- rows / profiles / events, counts only
  fields_pulled   text[] not null default '{}',          -- exactly which fields the last pull requested
  notes           text[] not null default '{}',          -- e.g. why a campaign has no A/B test
  vault_secret_id uuid,                      -- Klaviyo key reference; never selectable by users
  key_last4       text check (key_last4 is null or length(key_last4) = 4),
  settings        jsonb not null default
                  '{"feedback_metric": "Submitted Feedback", "baseline_rate": 0.04, "min_uplift": 0.25}'::jsonb,
  created_at      timestamptz not null default now(),
  unique (workspace_id, kind)
);

alter table public.data_sources enable row level security;
revoke all on public.data_sources from anon, authenticated;
-- every column except vault_secret_id
grant select (id, workspace_id, kind, status, last_sync_at, counts, fields_pulled, notes, key_last4,
              settings, created_at) on public.data_sources to anon, authenticated;
drop policy if exists ws_select on public.data_sources;
create policy ws_select on public.data_sources for select to anon, authenticated
  using (public.can_read(workspace_id));
-- members may change the source settings (feedback metric name, baseline, minimum uplift) only
grant update (settings) on public.data_sources to authenticated;
drop policy if exists ws_update_settings on public.data_sources;
create policy ws_update_settings on public.data_sources for update to authenticated
  using (public.can_write(workspace_id)) with check (public.can_write(workspace_id));

-- ---- Service-role-only RPCs ------------------------------------------------------------
-- store_klaviyo_key: called by the connect-klaviyo edge function after it validated the key and
-- checked that p_user_id owns the workspace. Re-checks ownership here (defence in depth).
create or replace function public.store_klaviyo_key(p_workspace_id uuid, p_user_id uuid, p_key text)
returns text
language plpgsql security definer set search_path = public as $$
declare src public.data_sources; sid uuid;
begin
  if not exists (select 1 from public.workspace_members
                  where workspace_id = p_workspace_id and user_id = p_user_id and role = 'owner')
     or public.is_demo(p_workspace_id) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  if p_key is null or length(p_key) < 8 or p_key ~ '\s' then
    raise exception 'invalid key';
  end if;
  insert into public.data_sources (workspace_id, kind) values (p_workspace_id, 'klaviyo')
  on conflict (workspace_id, kind) do nothing;
  select * into src from public.data_sources where workspace_id = p_workspace_id and kind = 'klaviyo';
  if src.vault_secret_id is null then
    sid := vault.create_secret(p_key, 'uplift_klaviyo_' || src.id::text, 'Uplift Klaviyo private key');
  else
    perform vault.update_secret(src.vault_secret_id, p_key);
    sid := src.vault_secret_id;
  end if;
  update public.data_sources
     set vault_secret_id = sid, key_last4 = right(p_key, 4), status = 'connected'
   where id = src.id;
  return right(p_key, 4);
end $$;
revoke all on function public.store_klaviyo_key(uuid, uuid, text) from public, anon, authenticated;
grant execute on function public.store_klaviyo_key(uuid, uuid, text) to service_role;

-- get_workspace_secrets: the worker's only way to the salt and the Klaviyo key.
create or replace function public.get_workspace_secrets(p_workspace_id uuid)
returns table (salt text, klaviyo_key text)
language sql security definer set search_path = public as $$
  select (select s.decrypted_secret from vault.decrypted_secrets s where s.id = w.salt_ref),
         (select s.decrypted_secret from vault.decrypted_secrets s
           where s.id = (select d.vault_secret_id from public.data_sources d
                          where d.workspace_id = w.id and d.kind = 'klaviyo'))
    from public.workspaces w
   where w.id = p_workspace_id and not w.is_demo;
$$;
revoke all on function public.get_workspace_secrets(uuid) from public, anon, authenticated;
grant execute on function public.get_workspace_secrets(uuid) to service_role;

-- disconnect_klaviyo: owner removes the key (Vault secret deleted, status not_connected)
create or replace function public.disconnect_klaviyo(p_workspace_id uuid) returns void
language plpgsql security definer set search_path = public as $$
declare sid uuid;
begin
  if not public.is_owner(p_workspace_id) then raise exception 'not allowed' using errcode = '42501'; end if;
  select vault_secret_id into sid from public.data_sources
   where workspace_id = p_workspace_id and kind = 'klaviyo';
  update public.data_sources set vault_secret_id = null, key_last4 = null, status = 'not_connected'
   where workspace_id = p_workspace_id and kind = 'klaviyo';
  if sid is not null then delete from vault.secrets where id = sid; end if;
end $$;
revoke all on function public.disconnect_klaviyo(uuid) from public, anon;
grant execute on function public.disconnect_klaviyo(uuid) to authenticated;

-- delete_workspace (redefined): also removes the Klaviyo key from Vault.
create or replace function public.delete_workspace(p_workspace_id uuid) returns void
language plpgsql security definer set search_path = public as $$
declare sref uuid; kids uuid[];
begin
  if not public.is_owner(p_workspace_id) or public.is_demo(p_workspace_id) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  select salt_ref into sref from public.workspaces where id = p_workspace_id;
  select array_agg(vault_secret_id) into kids from public.data_sources
   where workspace_id = p_workspace_id and vault_secret_id is not null;
  delete from public.workspaces where id = p_workspace_id;   -- cascades to every data table
  delete from vault.secrets where id = sref or id = any(coalesce(kids, '{}'));
end $$;

-- ---- Private CSV upload bucket ---------------------------------------------------------
-- Path: {workspace_id}/{any name}.csv. Members upload into their own folder only. Users can never
-- read, list or download uploads; the worker downloads with the service role and deletes the file
-- after processing (also on failure).
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('uploads', 'uploads', false, 52428800, array['text/csv'])
on conflict (id) do update set public = false;

create or replace function public.upload_folder_writable(object_name text) returns boolean
language sql stable security definer set search_path = public as $$
  select case
    when (storage.foldername(object_name))[1] ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
      then public.can_write(((storage.foldername(object_name))[1])::uuid)
    else false
  end;
$$;
revoke all on function public.upload_folder_writable(text) from public;
grant execute on function public.upload_folder_writable(text) to authenticated;

drop policy if exists uplift_uploads_insert on storage.objects;
create policy uplift_uploads_insert on storage.objects for insert to authenticated
  with check (bucket_id = 'uploads' and public.upload_folder_writable(name));

-- enable_csv_source: a member turns on CSV upload for the workspace (no secret involved)
create or replace function public.enable_csv_source(p_workspace_id uuid) returns uuid
language plpgsql security definer set search_path = public as $$
declare sid uuid;
begin
  if not public.can_write(p_workspace_id) then raise exception 'not allowed' using errcode = '42501'; end if;
  insert into public.data_sources (workspace_id, kind, status) values (p_workspace_id, 'csv', 'connected')
  on conflict (workspace_id, kind) do update set status = 'connected'
  returning id into sid;
  return sid;
end $$;
revoke all on function public.enable_csv_source(uuid) from public, anon;
grant execute on function public.enable_csv_source(uuid) to authenticated;
