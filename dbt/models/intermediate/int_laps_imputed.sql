-- One row per lap with a single missing timing value rebuilt. The lap time is the sum of the
-- three sectors, so when exactly one of S1, S2, S3 and LapTime is missing it can be solved for.
-- Port of sql/01_staging.sql; mirrors clean.impute_single_missing.
with counted as (
    select
        *,
        (S1 is null)::int + (S2 is null)::int + (S3 is null)::int + (LapTime is null)::int as n_missing
    from {{ ref('stg_fastf1__laps') }}
),
solved as (
    select
        *,
        case when n_missing = 1 and S1 is null then LapTime - (S2 + S3) end as s1_fill,
        case when n_missing = 1 and S2 is null then LapTime - (S1 + S3) end as s2_fill,
        case when n_missing = 1 and S3 is null then LapTime - (S1 + S2) end as s3_fill,
        case when n_missing = 1 and LapTime is null then S1 + S2 + S3 end as lap_fill
    from counted
)
select
    lap_key, session_id, round, driver_number,
    Year, Event, Session, Driver, Team, LapNumber, Stint, Compound, TyreLife,
    TrackStatus, IsAccurate, Deleted, InPit,
    -- A rebuilt sector must be positive; a negative one means the row is corrupt.
    case when s1_fill > 0 then s1_fill else S1 end as S1,
    case when s2_fill > 0 then s2_fill else S2 end as S2,
    case when s3_fill > 0 then s3_fill else S3 end as S3,
    coalesce(LapTime, lap_fill) as LapTime,
    case
        when s1_fill > 0 then 'S1'
        when s2_fill > 0 then 'S2'
        when s3_fill > 0 then 'S3'
        when lap_fill is not null then 'LapTime'
        else ''
    end as Imputed
from solved
