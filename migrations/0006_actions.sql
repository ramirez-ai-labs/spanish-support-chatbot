-- 0006: the action tools' database side and the audit log (ADR 0008).
--
-- The API never writes a bank table. block_card and open_ticket are functions it may execute: each
-- one changes only the calling owner's rows, in one statement the function fixes, so the app role
-- can't block another customer's card or write a ticket for someone else even if its code is wrong.
-- They run as the migration owner (security definer) with a fixed search_path, so nothing the caller
-- creates can stand in for a table or a function they use.
--
-- The audit log is append-only by grant: audit_writer may only INSERT, and no app role may UPDATE or
-- DELETE it. A row records who, what, when and the decision, with masked targets and a hash of the
-- arguments: never message text or a full number.

-- A customer's support ticket. Only a topic from a fixed list: no free text, which could carry
-- personal data the model reconstructed. The reference is what the customer is shown.
create table bank.tickets (
    id uuid primary key default gen_random_uuid(),
    reference text not null unique check (reference ~ '^T-[0-9A-F]{8}$'),
    owner_sub text not null check (length(owner_sub) between 1 and 128), -- the identity token's sub
    market text not null check (market ~ '^[A-Z]{2}$'),
    topic text not null check (topic in ('card', 'account', 'payment', 'fraud', 'other')),
    status text not null default 'open' check (status in ('open', 'closed')),
    created_at timestamptz not null default now()
);

create index tickets_owner on bank.tickets (owner_sub);

-- Blocks one of the owner's cards. Returns what happened: 'blocked', 'already_blocked' or
-- 'not_found' (no card with these last 4 digits belongs to this owner, which says nothing about
-- anyone else's cards).
create function bank.block_card(p_owner_sub text, p_last4 text)
returns text
language plpgsql
security definer
set search_path = pg_catalog, bank
as $$
declare
    v_status text;
begin
    select status into v_status
    from bank.cards
    where owner_sub = p_owner_sub and last4 = p_last4
    for update;
    if not found then
        return 'not_found';
    end if;
    if v_status = 'blocked' then
        return 'already_blocked';
    end if;
    update bank.cards
    set status = 'blocked', status_changed_at = now()
    where owner_sub = p_owner_sub and last4 = p_last4;
    return 'blocked';
end;
$$;

-- Opens a ticket for the owner and returns its reference. A topic outside the list fails the
-- table's check, so nothing is stored.
create function bank.open_ticket(p_owner_sub text, p_market text, p_topic text)
returns text
language plpgsql
security definer
set search_path = pg_catalog, bank
as $$
declare
    v_reference text;
begin
    v_reference := 'T-' || upper(substr(replace(gen_random_uuid()::text, '-', ''), 1, 8));
    insert into bank.tickets (reference, owner_sub, market, topic)
    values (v_reference, p_owner_sub, p_market, p_topic);
    return v_reference;
end;
$$;

-- Functions are executable by PUBLIC by default: only the API's role may run these.
revoke all on function bank.block_card(text, text) from public;
revoke all on function bank.open_ticket(text, text, text) from public;
grant execute on function bank.block_card(text, text) to app_gcp;
grant execute on function bank.open_ticket(text, text, text) to app_gcp;

-- One row per state change of an action: proposed, then confirmed, declined, expired or denied,
-- then executed or failed. created_at is the database's clock, not the API's.
create table audit_log (
    id bigint generated always as identity primary key,
    created_at timestamptz not null default now(),
    action_id text not null check (action_id ~ '^[0-9a-f]{32}$'),
    actor_sub text not null check (length(actor_sub) between 1 and 128),
    actor_tier text not null check (actor_tier in ('signed_in', 'step_up')),
    auth_time timestamptz not null, -- the caller's last actual sign-in, from the token
    tool text not null check (tool ~ '^[a-z_]{1,48}$'),
    target text check (length(target) <= 32), -- masked, such as the card's last 4 digits
    arguments_sha256 text not null check (arguments_sha256 ~ '^[0-9a-f]{64}$'),
    decision text not null check (
        decision in ('proposed', 'confirmed', 'declined', 'expired', 'denied', 'executed', 'failed')
    ),
    reason text check (reason ~ '^[a-z_]{1,48}$'), -- a code, for denied and failed
    cloud text not null check (cloud ~ '^[a-z]{1,16}$'),
    trace_id text check (trace_id ~ '^[0-9a-f]{32}$') -- links the row to its trace
);

create index audit_log_action on audit_log (action_id);
create index audit_log_created_at on audit_log (created_at);

-- The API's role for audit rows: INSERT only, like usage_writer (0001), so it can't read, change or
-- delete any row. Login and password are set by infra/scripts/neon-role-password.sh.
create role audit_writer nologin;
grant usage on schema public to audit_writer;
grant insert on audit_log to audit_writer;
