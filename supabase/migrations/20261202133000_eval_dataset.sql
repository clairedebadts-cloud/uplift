-- Migration 003: eval_results holds more than one eval set. Existing rows are heldout_v1.
alter table public.eval_results add column if not exists dataset text not null default 'heldout_v1';
alter table public.eval_results drop constraint if exists eval_results_pkey;
alter table public.eval_results add primary key (model, dataset);
