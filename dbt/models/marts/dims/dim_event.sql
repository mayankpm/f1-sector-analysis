-- One row per Grand Prix. The key is (year, round), which stays stable when an event is
-- renamed (Brazilian became São Paulo in 2021); the names from each source are attributes.
with races as (
    select * from {{ ref('stg_jolpica__races') }}
),
fastf1 as (
    select distinct year, round, event, event_name, official_event_name, event_format
    from {{ ref('stg_fastf1__schedule') }}
),
openf1 as (
    select year, round, meeting_key, meeting_name from {{ ref('stg_openf1__meetings') }} where round is not null
)
select
    {{ surrogate_key(['r.year', 'r.round']) }} as event_key,
    r.year,
    r.round,
    coalesce(f.event, replace(r.race_name, ' Grand Prix', '')) as event,
    r.race_name as event_name,
    f.official_event_name,
    r.race_date as event_date,
    r.circuit_id,
    r.circuit_name,
    r.locality,
    r.country,
    coalesce(f.event_format, case when r.s_start_utc is not null then 'sprint' else 'conventional' end) as event_format,
    o.meeting_key as openf1_meeting_key
from races as r
left join fastf1 as f using (year, round)
left join openf1 as o using (year, round)
