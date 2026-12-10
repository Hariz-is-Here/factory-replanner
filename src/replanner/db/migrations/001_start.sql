create table staff (
    id bigserial primary key,
    username text not null unique,
    display_name text not null default '',
    role text not null check (role in ('viewer', 'planner', 'admin')),
    password_hash text not null,
    active boolean not null default true,
    failed_signins int not null default 0,
    locked_until timestamptz,
    created_at timestamptz not null default now()
);

create table sessions (
    token_hash text primary key,
    staff_id bigint not null references staff (id) on delete cascade,
    csrf text not null,
    flash text not null default '',
    expires_at timestamptz not null
);

create table audit_log (
    id bigserial primary key,
    at timestamptz not null default now(),
    actor text not null,
    action text not null,
    object_type text not null default '',
    object_id text not null default '',
    detail jsonb not null default '{}'
);

create table factory_runs (
    id bigserial primary key,
    started_at timestamptz not null default now(),
    first_day int not null,
    master jsonb not null,
    active boolean not null default true
);

create table messages (
    run_id bigint not null references factory_runs (id) on delete cascade,
    message_id text not null,
    day int not null,
    sender text not null,
    channel text not null,
    body text not null,
    suspicious boolean not null default false,
    notes jsonb not null default '[]',
    read_by text not null default '',
    read_seconds real not null default 0,
    received_at timestamptz not null default now(),
    primary key (run_id, message_id)
);

create table facts (
    id bigserial primary key,
    run_id bigint not null references factory_runs (id) on delete cascade,
    message_id text not null,
    heard_day int not null,
    fact jsonb not null,
    status text not null check (status in ('active', 'check', 'needs_review', 'rejected')),
    source text not null default '',
    quote text not null default '',
    reasons jsonb not null default '[]',
    reviewed_by text,
    reviewed_at timestamptz
);
create index facts_by_run on facts (run_id, heard_day);

create table plans (
    id bigserial primary key,
    run_id bigint not null references factory_runs (id) on delete cascade,
    day int not null,
    version int not null,
    trigger text not null,
    basis text not null default '',
    payload jsonb not null,
    view jsonb not null,
    explanation text not null,
    explained_by text not null,
    notes jsonb not null default '[]',
    problems jsonb not null default '[]',
    fallback boolean not null default false,
    timings jsonb not null default '{}',
    status text not null default 'ready' check (status in ('ready', 'sent', 'replaced', 'missed')),
    created_at timestamptz not null default now(),
    sent_at timestamptz,
    sent_by text,
    unique (run_id, day, version)
);

create table decisions (
    id bigserial primary key,
    run_id bigint not null references factory_runs (id) on delete cascade,
    day int not null,
    key text not null,
    kind text not null,
    title text not null,
    detail text not null default '',
    amount numeric(14, 2) not null default 0,
    status text not null default 'pending' check (status in ('pending', 'approved', 'declined', 'expired')),
    decided_by text,
    decided_at timestamptz,
    unique (run_id, key)
);

create table day_results (
    run_id bigint not null references factory_runs (id) on delete cascade,
    day int not null,
    plan_id bigint references plans (id),
    cost numeric(14, 2) not null,
    report jsonb not null default '{}',
    recorded_at timestamptz not null default now(),
    primary key (run_id, day)
);

create table jobs (
    id bigserial primary key,
    kind text not null,
    payload jsonb not null default '{}',
    status text not null default 'waiting' check (status in ('waiting', 'running', 'done', 'failed')),
    attempts int not null default 0,
    error text not null default '',
    created_at timestamptz not null default now(),
    run_after timestamptz not null default now(),
    started_at timestamptz,
    finished_at timestamptz
);
create unique index one_waiting_replan on jobs (kind) where status = 'waiting' and kind = 'replan';
create index jobs_waiting on jobs (run_after) where status = 'waiting';

create table questions (
    id bigserial primary key,
    staff_id bigint not null references staff (id) on delete cascade,
    day int not null,
    question text not null,
    answer text not null,
    looked_at jsonb not null default '[]',
    checked boolean not null,
    seconds real not null,
    asked_at timestamptz not null default now()
);
create index questions_by_staff on questions (staff_id, id);

create table live_state (
    id int primary key default 1 check (id = 1),
    clock jsonb not null default '{}',
    simulator_ok boolean not null default false,
    simulator_error text not null default '',
    worker_seen timestamptz,
    changed bigint not null default 0
);
insert into live_state (id) values (1);
