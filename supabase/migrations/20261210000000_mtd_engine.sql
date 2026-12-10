-- My Truck Daily engine: tables, media bucket, pg_cron trigger + watchdog.
-- Lives in the ticker-daily project next to TickerDaily; touches only mtd_* tables, the mtd_ops schema,
-- the mtd-media bucket and the mtd-* cron jobs.
--
-- Schedule (America/New_York), mirrored from engine/slots.py:
--   07:30 morning carousel (dispatch from 07:15)   18:00 evening reel (dispatch from 17:30)
--   a slot can start up to 3 h late; later than that it is skipped (and alerted).
-- posting_enabled (mtd_state) is the master switch: while it isn't 'true', tick() and watchdog() do nothing.

-- ---------------------------------------------------------------- tables (RLS on, no policies: service role only)
create table if not exists public.mtd_slots (
  slot        text primary key,                 -- 'YYYY-MM-DDTHHMM' (New York); the PK is the atomic claim
  kind        text not null,                    -- morning | evening
  plan        text,                             -- diesel | news | tip | reel (what was posted / attempted)
  run_id      text,
  claimed_at  timestamptz not null default now(),
  status      text,                             -- posted | error (null while running)
  detail      text,
  finished_at timestamptz
);

create table if not exists public.mtd_stories (
  id         bigint generated always as identity primary key,
  at         timestamptz not null default now(),
  url_key    text not null unique,
  title_key  text not null,
  title      text,
  url        text,
  source     text,
  status     text not null default 'published',  -- published | rejected
  slot       text,
  post_kind  text,
  reason     text
);
create index if not exists mtd_stories_title_key on public.mtd_stories (title_key);
create index if not exists mtd_stories_at on public.mtd_stories (at);

create table if not exists public.mtd_posts (
  id           bigint generated always as identity primary key,
  at           timestamptz not null default now(),
  slot         text,
  kind         text,
  plan         text,
  ig_media_id  text,
  permalink    text,
  story_url    text,
  title        text,
  model        text,
  media        jsonb,
  fb_post_id   text
);

create table if not exists public.mtd_publish_log (
  id         bigint generated always as identity primary key,
  at         timestamptz not null default now(),
  slot       text,
  mode       text,
  plan       text,
  attempt    int,
  stage      text,
  ok         boolean,
  reason     text,
  hint       text,
  story_url  text,
  model      text,
  run_id     text,
  runner     text
);
create index if not exists mtd_publish_log_at on public.mtd_publish_log (at);

create table if not exists public.mtd_state (
  key         text primary key,
  value       text,
  updated_at  timestamptz not null default now()
);

create table if not exists public.mtd_alerts (
  id      bigint generated always as identity primary key,
  at      timestamptz not null default now(),
  slot    text not null,
  reason  text not null,
  unique (slot, reason)
);

create table if not exists public.mtd_trigger_log (
  id          bigint generated always as identity primary key,
  at          timestamptz not null default now(),
  source      text,
  mode        text,
  slot        text,
  request_id  bigint
);
create index if not exists mtd_trigger_log_slot on public.mtd_trigger_log (slot, at);

do $$
declare t text;
begin
  foreach t in array array['mtd_slots','mtd_stories','mtd_posts','mtd_publish_log','mtd_state','mtd_alerts','mtd_trigger_log']
  loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on public.%I from anon, authenticated', t);
  end loop;
end $$;

insert into public.mtd_state (key, value) values ('posting_enabled', 'false') on conflict (key) do nothing;

-- ---------------------------------------------------------------- media bucket (public: Instagram fetches the URLs)
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('mtd-media', 'mtd-media', true, 314572800, array['image/jpeg', 'image/png', 'video/mp4'])
on conflict (id) do update set public = true, file_size_limit = excluded.file_size_limit,
                               allowed_mime_types = excluded.allowed_mime_types;

-- ---------------------------------------------------------------- ops functions
create schema if not exists mtd_ops;
revoke all on schema mtd_ops from public, anon, authenticated;

create or replace function mtd_ops.enabled() returns boolean
language sql stable set search_path to '' as $$
  select coalesce((select value = 'true' from public.mtd_state where key = 'posting_enabled'), false)
$$;

-- slot start as a New York wall-clock timestamp (no time zone)
create or replace function mtd_ops.slot_start(p_slot text) returns timestamp
language sql immutable set search_path to '' as $$
  select to_timestamp(p_slot, 'YYYY-MM-DD"T"HH24MI')::timestamp
$$;

-- the slot a trigger should run now: start - lead <= now < start + 3 h  (lead: 15 min morning, 30 min evening)
create or replace function mtd_ops.due_slot() returns text
language sql stable set search_path to '' as $$
  with t as (select (now() at time zone 'America/New_York') as ny,
                    date_trunc('day', now() at time zone 'America/New_York') as day),
       s as (select * from (values ('0730', interval '7 hours 30 minutes', interval '15 minutes'),
                                   ('1800', interval '18 hours',            interval '30 minutes')) v(hhmm, at_, lead))
  select to_char(t.day, 'YYYY-MM-DD') || 'T' || s.hhmm
  from t, s
  where t.ny >= t.day + s.at_ - s.lead and t.ny < t.day + s.at_ + interval '3 hours'
  order by s.at_ desc
  limit 1
$$;

-- latest slot that started at least 30 minutes ago and less than 4 hours ago (what the watchdog checks)
create or replace function mtd_ops.watch_slot() returns text
language sql stable set search_path to '' as $$
  with t as (select (now() at time zone 'America/New_York') as ny,
                    date_trunc('day', now() at time zone 'America/New_York') as day),
       s as (select * from (values ('0730', interval '7 hours 30 minutes'), ('1800', interval '18 hours')) v(hhmm, at_))
  select to_char(t.day, 'YYYY-MM-DD') || 'T' || s.hhmm
  from t, s
  where t.ny >= t.day + s.at_ + interval '30 minutes' and t.ny < t.day + s.at_ + interval '4 hours'
  order by s.at_ desc
  limit 1
$$;

create or replace function mtd_ops.github_post(p_path text, p_body jsonb) returns bigint
language plpgsql security definer set search_path to '' as $$
declare
  tok text;
  rid bigint;
begin
  select decrypted_secret into tok from vault.decrypted_secrets where name = 'mtd_github_dispatch_token';
  if tok is null then
    raise exception 'Vault secret mtd_github_dispatch_token is missing';
  end if;
  select net.http_post(
    url     := 'https://api.github.com/repos/leosmc07-ops/mytruckdaily-engine/' || p_path,
    body    := p_body,
    headers := jsonb_build_object(
      'Authorization', 'Bearer ' || tok,
      'Accept', 'application/vnd.github+json',
      'X-GitHub-Api-Version', '2022-11-28',
      'User-Agent', 'mytruckdaily-pg-cron',
      'Content-Type', 'application/json'),
    timeout_milliseconds := 15000) into rid;
  return rid;
end $$;

create or replace function mtd_ops.dispatch(p_mode text, p_slot text, p_source text default 'pg_cron') returns bigint
language plpgsql security definer set search_path to '' as $$
declare rid bigint;
begin
  rid := mtd_ops.github_post('actions/workflows/post.yml/dispatches', jsonb_build_object(
    'ref', 'main',
    'inputs', jsonb_build_object('mode', p_mode, 'slot', coalesce(p_slot, ''), 'source', p_source)));
  insert into public.mtd_trigger_log (source, mode, slot, request_id) values (p_source, p_mode, p_slot, rid);
  return rid;
end $$;

create or replace function mtd_ops.alert(p_slot text, p_reason text, p_detail text) returns void
language plpgsql security definer set search_path to '' as $$
begin
  insert into public.mtd_alerts (slot, reason) values (p_slot, p_reason) on conflict do nothing;
  if not found then
    return;                                   -- already alerted (by the engine or an earlier watchdog pass)
  end if;
  perform mtd_ops.github_post('actions/workflows/alert.yml/dispatches', jsonb_build_object(
    'ref', 'main',
    'inputs', jsonb_build_object('subject', 'My Truck Daily: slot ' || p_slot || ' ' || p_reason,
                                 'message', left(coalesce(p_detail, ''), 900))));
end $$;

-- every 5 minutes: dispatch the due slot once (unless claimed, or dispatched in the last 25 minutes)
create or replace function mtd_ops.tick() returns text
language plpgsql security definer set search_path to '' as $$
declare s text;
begin
  if not mtd_ops.enabled() then
    return null;
  end if;
  s := mtd_ops.due_slot();
  if s is null
     or exists (select 1 from public.mtd_slots where slot = s)
     or exists (select 1 from public.mtd_trigger_log
                where slot = s and mode = 'scheduled' and at > now() - interval '25 minutes') then
    return null;
  end if;
  perform mtd_ops.dispatch('scheduled', s, 'pg_cron');
  return s;
end $$;

-- every 10 minutes: a slot not claimed 30 minutes after its start is re-triggered and alerted;
-- a slot that ended in error, or was claimed but never finished within 90 minutes, is alerted.
create or replace function mtd_ops.watchdog() returns void
language plpgsql security definer set search_path to '' as $$
declare
  s text;
  r public.mtd_slots%rowtype;
  runs text := 'https://github.com/leosmc07-ops/mytruckdaily-engine/actions/workflows/post.yml';
begin
  if not mtd_ops.enabled() then
    return;
  end if;
  s := mtd_ops.watch_slot();
  if s is null then
    return;
  end if;
  select * into r from public.mtd_slots where slot = s;
  if not found then
    if (now() at time zone 'America/New_York') < mtd_ops.slot_start(s) + interval '3 hours'
       and not exists (select 1 from public.mtd_trigger_log
                       where slot = s and mode = 'scheduled' and at > now() - interval '25 minutes') then
      perform mtd_ops.dispatch('scheduled', s, 'watchdog');
    end if;
    perform mtd_ops.alert(s, 'did not run',
      'No run claimed slot ' || s || ' within 30 minutes of its start. The watchdog re-triggered it. Runs: ' || runs);
  elsif r.status = 'error' then
    perform mtd_ops.alert(s, 'error',
      'Slot ' || s || ' (' || r.kind || ') ended with an error: ' || coalesce(r.detail, '')
      || E'\nRun: https://github.com/leosmc07-ops/mytruckdaily-engine/actions/runs/' || coalesce(r.run_id, ''));
  elsif r.status is null and r.claimed_at < now() - interval '90 minutes' then
    perform mtd_ops.alert(s, 'stuck',
      'Slot ' || s || ' was claimed at ' || r.claimed_at || ' but never finished (cancelled or timed out).'
      || E'\nRun: https://github.com/leosmc07-ops/mytruckdaily-engine/actions/runs/' || coalesce(r.run_id, ''));
  end if;
end $$;

revoke all on all functions in schema mtd_ops from public, anon, authenticated;

-- ---------------------------------------------------------------- cron jobs (replace any earlier mtd-* jobs)
do $$
declare j record;
begin
  for j in select jobname from cron.job where jobname like 'mtd-%' loop
    perform cron.unschedule(j.jobname);
  end loop;
end $$;

select cron.schedule('mtd-dispatch', '*/5 * * * *', 'select mtd_ops.tick()');
select cron.schedule('mtd-watchdog', '*/10 * * * *', 'select mtd_ops.watchdog()');
select cron.schedule('mtd-cleanup', '29 4 * * *',
  $$delete from public.mtd_trigger_log where at < now() - interval '30 days';
    delete from public.mtd_publish_log where at < now() - interval '120 days'$$);
