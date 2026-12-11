begin;

-- Balance integrity backstop (audit finding D15). Balances were only
-- protected by code-side clamping, while the leaderboard projection
-- masked negatives with greatest(0, ...) instead of rejecting them.
-- This constraint makes a negative wallet unpersistable: a bug that
-- would write one now fails the save loudly instead of corrupting the
-- balance silently. A missing 'grams' key yields NULL and passes, as
-- before; non-integer grams already fail the generated balance
-- column's cast today.
--
-- Pre-apply scan of the live table (2026-12-11): 43 profiles, zero
-- with negative grams, zero with non-integer grams, zero missing the
-- key; every code path that writes grams clamps or pre-checks the
-- balance under the scope lock, and the admin balance setter rejects
-- negatives explicitly.
alter table public.guild_profiles
    add constraint guild_profiles_grams_nonnegative
    check ((data ->> 'grams')::bigint >= 0);

insert into public.app_schema_migrations (version)
values ('006_grams_nonnegative_check')
on conflict (version) do nothing;

commit;
