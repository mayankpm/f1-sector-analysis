{{ config(materialized='incremental', unique_key='session_id', incremental_strategy='delete+insert',
          pre_hook="{{ delete_changed_sessions(ref('int_laps_cleaned')) }}") }}

-- One row per driver and session: best lap, theoretical best from the driver's best sectors,
-- and the sector where they lose the most to the fastest driver. Port of marts.driver_summary
-- in sql/03_marts.sql; mirrors aggregate.driver_summary.
with laps as (
    select * from {{ ref('int_laps_cleaned') }}
    {{ changed_sessions(ref('int_laps_cleaned')) }}
),
clean_laps as (
    select session_id, _version, Year, Event, Session, Driver, Team,
           count(*) as CleanLaps, min(LapTime) as BestLap, median(LapTime) as MedianLap
    from laps
    where Included
    group by all
),
total as (
    select session_id, Driver, count(*) as TotalLaps
    from laps
    group by all
),
sectors as (
    select
        session_id, Driver,
        max(Best) filter (Sector = 'S1') as b1,
        max(Best) filter (Sector = 'S2') as b2,
        max(Best) filter (Sector = 'S3') as b3,
        max(DeltaBest) filter (Sector = 'S1') as d1,
        max(DeltaBest) filter (Sector = 'S2') as d2,
        max(DeltaBest) filter (Sector = 'S3') as d3
    from {{ ref('sector_summary') }}
    where session_id in (select session_id from laps)
    group by all
)
select
    c.*,
    t.TotalLaps,
    s.b1 + s.b2 + s.b3 as TheoreticalBest,
    -- Ties go to the earlier sector.
    case when s.d1 >= s.d2 and s.d1 >= s.d3 then 'S1' when s.d2 >= s.d3 then 'S2' else 'S3' end as WeakestSector,
    greatest(s.d1, s.d2, s.d3) as WeakestSectorDelta,
    c.BestLap - (s.b1 + s.b2 + s.b3) as TheoreticalGain,
    c.BestLap - min(c.BestLap) over (partition by c.session_id) as GapToPole
from clean_laps as c
join total as t using (session_id, Driver)
left join sectors as s using (session_id, Driver)
