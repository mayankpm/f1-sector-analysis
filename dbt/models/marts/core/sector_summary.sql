{{ config(materialized='incremental', unique_key='session_id', incremental_strategy='delete+insert',
          pre_hook="{{ delete_changed_sessions(ref('int_laps_cleaned')) }}") }}

-- One row per driver, session and sector: the spread of clean sector times and the gaps to
-- others. Port of marts.sector_summary in sql/03_marts.sql; mirrors aggregate.sector_summary.
with laps as (
    select * from {{ ref('int_laps_cleaned') }}
    {{ changed_sessions(ref('int_laps_cleaned')) }}
),
sectors as (
    unpivot (select session_id, _version, Year, Event, Session, Driver, Team, S1, S2, S3 from laps where Included)
    on S1, S2, S3
    into name Sector value SectorTime
),
stats as (
    select
        session_id, _version, Year, Event, Session, Driver, Team, Sector,
        count(*) as Laps,
        min(SectorTime) as Best,
        median(SectorTime) as Median,
        avg(SectorTime) as Mean,
        stddev_samp(SectorTime) as Std,
        quantile_cont(SectorTime, 0.25) as P25,
        quantile_cont(SectorTime, 0.75) as P75
    from sectors
    group by all
)
select
    *,
    Best - min(Best) over s as DeltaBest,
    Median - median(Median) over s as DeltaMedian,
    rank() over (partition by session_id, Sector order by Best) as RankBest,
    -- Teammate: the other car of the same team, only when both cars have clean laps.
    case when count(Best) over t = 2 then Best - (sum(Best) over t - Best) end as DeltaTeammateBest,
    case when count(Median) over t = 2 then Median - (sum(Median) over t - Median) end as DeltaTeammateMedian
from stats
window
    s as (partition by session_id, Sector),
    t as (partition by session_id, Sector, Team)
