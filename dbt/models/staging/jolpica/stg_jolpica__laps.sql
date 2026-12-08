-- One row per driver and race lap from Jolpica: position and lap time.
with laps as (
    {{ bronze_snapshot('jolpica', 'laps') }}
)
select
    _year || '_' || _session as session_id,
    cast(season as integer) as year,
    cast(round as integer) as round,
    driverId as driver_id,
    lap as lap_number,
    cast(position as integer) as position,
    {{ lap_seconds('time') }} as lap_time_s,
    _fetched_at
from laps
