-- Migration 007: Vault secrets are removed whenever their owner row is deleted, by any path
-- (delete_workspace, cascade, service role, dashboard). Before this, only delete_workspace and
-- disconnect_klaviyo removed them; a direct delete left the salt and the Klaviyo key in Vault.

create or replace function public.vault_cleanup_workspace() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if old.salt_ref is not null then
    delete from vault.secrets where id = old.salt_ref;
  end if;
  return old;
end $$;

create or replace function public.vault_cleanup_data_source() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if old.vault_secret_id is not null then
    delete from vault.secrets where id = old.vault_secret_id;
  end if;
  return old;
end $$;

revoke all on function public.vault_cleanup_workspace(), public.vault_cleanup_data_source()
  from public, anon, authenticated;

drop trigger if exists vault_cleanup on public.workspaces;
create trigger vault_cleanup after delete on public.workspaces
  for each row execute function public.vault_cleanup_workspace();

-- fires for cascaded deletes too (workspace deleted -> its data_sources rows deleted)
drop trigger if exists vault_cleanup on public.data_sources;
create trigger vault_cleanup after delete on public.data_sources
  for each row execute function public.vault_cleanup_data_source();

-- delete_workspace: the triggers now remove the secrets
create or replace function public.delete_workspace(p_workspace_id uuid) returns void
language plpgsql security definer set search_path = public as $$
begin
  if not public.is_owner(p_workspace_id) or public.is_demo(p_workspace_id) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  delete from public.workspaces where id = p_workspace_id;   -- cascades; triggers clean Vault
end $$;
