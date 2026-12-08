-- One row per car in a session: number, acronym, name and team as OpenF1 lists them.
with drivers as (
    {{ bronze_snapshot('openf1', 'drivers') }}
)
select
    d.session_key,
    s.session_id,
    s.year,
    s.round,
    d.driver_number,
    d.name_acronym,
    d.full_name,
    d.first_name,
    d.last_name,
    d.team_name,
    d.country_code,
    d._fetched_at
from drivers as d
join {{ ref('stg_openf1__sessions') }} as s using (session_key)
