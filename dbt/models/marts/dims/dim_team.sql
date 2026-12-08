-- One row per team (constructor), keyed by Jolpica's constructorId. Each source names teams
-- differently (Jolpica "RB F1 Team", FastF1 and OpenF1 "RB"), so the names each one uses are
-- kept as attributes; the id is what joins.
with jolpica as (
    select team_id, arg_max(team_name, year * 100 + round) as team_name,
           any_value(team_nationality) as nationality, min(year) as first_season, max(year) as last_season
    from {{ ref('stg_jolpica__results') }}
    group by team_id
),
fastf1 as (
    select team_id, list(distinct team_name order by team_name) as fastf1_names
    from {{ ref('stg_fastf1__results') }}
    group by team_id
),
openf1 as (
    -- OpenF1 has no team id: its team name is tied to the id through the resolved driver.
    select r.team_id, list(distinct d.team_name order by d.team_name) as openf1_names
    from {{ ref('stg_openf1__drivers') }} as d
    join {{ ref('int_driver_xref') }} as x
        on x.source = 'openf1' and x.session_id = d.session_id and x.source_key = d.driver_number::varchar
    join {{ ref('int_driver_team_rounds') }} as r
        on r.driver_id = x.driver_id and r.year = d.year and r.round = d.round
    group by r.team_id
)
select {{ surrogate_key(['j.team_id']) }} as team_key, j.*, f.fastf1_names, o.openf1_names
from jolpica as j
left join fastf1 as f using (team_id)
left join openf1 as o using (team_id)
