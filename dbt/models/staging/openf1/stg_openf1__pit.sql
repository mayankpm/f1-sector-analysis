with pit as (
    {{ bronze_snapshot('openf1', 'pit') }}
)
select session_key, driver_number, lap_number, {{ utc_ts('date') }} as ts, pit_duration, _fetched_at
from pit
