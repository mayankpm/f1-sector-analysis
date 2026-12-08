-- One row per lap, in the shape load.laps_to_frame gives the pandas pipeline: times in
-- seconds, one InPit flag, unknown Deleted and IsAccurate as false.
with laps as (
    {{ bronze_snapshot('fastf1', 'laps') }}
),
events as (
    select distinct year, round, event from {{ ref('stg_fastf1__schedule') }}
)
select
    {{ surrogate_key(['l._year', 'l._session', 'l.Driver', 'l.LapNumber']) }} as lap_key,
    l._year || '_' || l._session as session_id,
    l._year as Year,
    e.event as Event,
    split_part(l._session, '_', 2) as Session,
    cast(split_part(l._session, '_', 1) as integer) as round,
    l.Driver,
    l.DriverNumber as driver_number,
    l.Team,
    cast(l.LapNumber as bigint) as LapNumber,
    l.Stint,
    l.Compound,
    l.TyreLife,
    coalesce(l.TrackStatus, '') as TrackStatus,
    coalesce(l.IsAccurate, false) as IsAccurate,
    coalesce(l.Deleted, false) as Deleted,
    l.PitInTime is not null or l.PitOutTime is not null as InPit,
    l.Sector1Time as S1,
    l.Sector2Time as S2,
    l.Sector3Time as S3,
    l.LapTime,
    l._fetched_at
from laps as l
join events as e on e.year = l._year and e.round = cast(split_part(l._session, '_', 1) as integer)
