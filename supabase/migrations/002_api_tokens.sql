begin;

create table if not exists public.api_tokens (
    id uuid primary key,
    user_id uuid not null references auth.users(id) on delete cascade,
    name text not null,
    prefix text not null,
    token_hash text not null unique,
    created_at timestamptz not null default now(),
    last_used_at timestamptz
);
create index if not exists api_tokens_owner_idx on public.api_tokens (user_id, created_at desc, id desc);

alter table public.api_tokens enable row level security;
revoke all on public.api_tokens from public, anon, authenticated;
grant select (id, user_id, name, prefix, created_at, last_used_at), delete
    on public.api_tokens to authenticated;
grant select, insert, update, delete on public.api_tokens to service_role;

drop policy if exists "API tokens select" on public.api_tokens;
create policy "API tokens select" on public.api_tokens for select to authenticated
    using ((select auth.uid()) = user_id);
drop policy if exists "API tokens delete" on public.api_tokens;
create policy "API tokens delete" on public.api_tokens for delete to authenticated
    using ((select auth.uid()) = user_id);

commit;
