-- One row per lap: start time, duration, sector times and speed traps.
with laps as (
    {{ bronze_snapshot('openf1', 'laps') }}
)
select
    l.session_key,
    s.session_id,
    l.driver_number,
    l.lap_number,
    {{ utc_ts('l.date_start') }} as date_start,
    l.lap_duration,
    l.duration_sector_1,
    l.duration_sector_2,
    l.duration_sector_3,
    l.i1_speed,
    l.i2_speed,
    l.st_speed,
    l.is_pit_out_lap,
    l._fetched_at
from laps as l
join {{ ref('stg_openf1__sessions') }} as s using (session_key)
