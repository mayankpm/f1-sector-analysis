-- One row per driver and session: the official classification, in the shape
-- load.results_to_frame gives the pandas pipeline, plus the ids used to resolve drivers.
with results as (
    {{ bronze_snapshot('fastf1', 'results') }}
),
events as (
    select distinct year, round, event from {{ ref('stg_fastf1__schedule') }}
)
select
    r._year || '_' || r._session as session_id,
    r._year as Year,
    e.event as Event,
    split_part(r._session, '_', 2) as Session,
    cast(split_part(r._session, '_', 1) as integer) as round,
    r.Abbreviation as Driver,
    r.Position,
    coalesce(r.Status, '') as Status,
    r.Laps,
    -- The driver's best counted qualifying time; least() skips the phases they didn't reach.
    least(r.Q1, r.Q2, r.Q3) as OfficialBest,
    -- FastF1 stores gaps for everyone but the winner.
    case when r.Position = 1 then r.Time end as RaceTime,
    r.DriverId as driver_id,
    r.DriverNumber as driver_number,
    r.TeamId as team_id,
    r.TeamName as team_name,
    r.FullName as full_name,
    r.CountryCode as country_code,
    r._fetched_at
from results as r
join events as e on e.year = r._year and e.round = cast(split_part(r._session, '_', 1) as integer)
