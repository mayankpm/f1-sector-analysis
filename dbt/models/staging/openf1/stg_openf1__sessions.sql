-- One row per OpenF1 session, with the year, round and code that identify it in every source.
with sessions as (
    {{ bronze_snapshot('openf1', 'sessions') }}
)
select
    s.session_key,
    s.meeting_key,
    s.year,
    m.round,
    s.session_name,
    {{ session_code('s.session_name') }} as session_code,
    s.year || '_' || lpad(m.round::varchar, 2, '0') || '_' || {{ session_code('s.session_name') }} as session_id,
    s.session_type,
    {{ utc_ts('s.date_start') }} as date_start,
    {{ utc_ts('s.date_end') }} as date_end,
    s._fetched_at
from sessions as s
join {{ ref('stg_openf1__meetings') }} as m using (meeting_key)
where m.round is not null and not coalesce(s.is_cancelled, false)
