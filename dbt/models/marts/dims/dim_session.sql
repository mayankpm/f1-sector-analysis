-- One row per session of every Grand Prix weekend, keyed by (year, round, session code), with
-- each source's own id for it. Start times come from the Jolpica schedule, with OpenF1's end
-- time where OpenF1 has the session.
with schedule as (
    unpivot (
        select year, round, fp1_start_utc as FP1, fp2_start_utc as FP2, fp3_start_utc as FP3,
               sq_start_utc as SQ, s_start_utc as S, q_start_utc as Q, race_start_utc as R
        from {{ ref('stg_jolpica__races') }}
    )
    on FP1, FP2, FP3, SQ, S, Q, R
    into name session_code value start_utc
),
openf1 as (
    select session_id, session_key, session_name, date_start, date_end from {{ ref('stg_openf1__sessions') }}
)
select
    {{ surrogate_key(['s.year', 's.round', 's.session_code']) }} as session_key,
    {{ surrogate_key(['s.year', 's.round']) }} as event_key,
    s.year || '_' || lpad(s.round::varchar, 2, '0') || '_' || s.session_code as session_id,
    s.year,
    s.round,
    s.session_code,
    case s.session_code
        when 'Q' then 'Qualifying' when 'S' then 'Sprint' when 'R' then 'Race'
        when 'SQ' then 'Sprint Qualifying' else 'Practice ' || right(s.session_code, 1)
    end as session_name,
    case when s.session_code in ('R', 'S') then 'race'
         when s.session_code in ('Q', 'SQ') then 'qualifying' else 'practice' end as session_type,
    s.start_utc,
    o.date_end as end_utc,
    o.session_key as openf1_session_key
from schedule as s
left join openf1 as o
    on o.session_id = s.year || '_' || lpad(s.round::varchar, 2, '0') || '_' || s.session_code
