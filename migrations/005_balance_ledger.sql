begin;

-- Append-only balance ledger (audit finding D7). One row per profile
-- flush that changed the wallet (grams) or dirty cash, written by the
-- 4-argument overload of the atomic save function below, in the same
-- transaction as the profile upsert it describes. Rows are never
-- updated or deleted by application code.
create table if not exists public.balance_events (
    id bigint generated always as identity primary key,
    guild_id bigint not null,
    user_id bigint not null,
    delta_grams bigint not null,
    delta_cash bigint not null,
    reason text not null,
    grams_after bigint not null,
    cash_after bigint not null,
    created_at timestamptz not null default now(),
    constraint balance_events_guild_id_positive check (guild_id > 0),
    constraint balance_events_user_id_positive check (user_id > 0)
);

create index if not exists balance_events_profile_idx
    on public.balance_events (guild_id, user_id, id desc);

alter table public.balance_events enable row level security;

revoke all on table public.balance_events from anon, authenticated;

-- Ledger-aware overload of the atomic scoped-record save. The original
-- 3-argument function stays in place for older code; this overload
-- performs the same upserts and inserts the batch's balance events in
-- the same transaction, so a profile write and its ledger rows commit
-- or roll back together.
create or replace function public.idle_grow_save_scoped_records(
    p_global_accounts jsonb,
    p_guild_profiles jsonb,
    p_guild_worlds jsonb,
    p_balance_events jsonb
)
returns void
language plpgsql
set search_path = public
as $$
begin
    perform public.idle_grow_save_scoped_records(
        p_global_accounts, p_guild_profiles, p_guild_worlds
    );

    insert into public.balance_events (
        guild_id, user_id, delta_grams, delta_cash,
        reason, grams_after, cash_after, created_at
    )
    select
        (record ->> 'guild_id')::bigint,
        (record ->> 'user_id')::bigint,
        (record ->> 'delta_grams')::bigint,
        (record ->> 'delta_cash')::bigint,
        coalesce(record ->> 'reason', 'balance_change'),
        (record ->> 'grams_after')::bigint,
        (record ->> 'cash_after')::bigint,
        coalesce((record ->> 'created_at')::timestamptz, now())
    from jsonb_array_elements(coalesce(p_balance_events, '[]'::jsonb)) as record;
end;
$$;

revoke all on function public.idle_grow_save_scoped_records(jsonb, jsonb, jsonb, jsonb)
    from public, anon, authenticated;
grant execute on function public.idle_grow_save_scoped_records(jsonb, jsonb, jsonb, jsonb)
    to service_role;

insert into public.app_schema_migrations (version)
values ('005_balance_ledger')
on conflict (version) do nothing;

commit;
