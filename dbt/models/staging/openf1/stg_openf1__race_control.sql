with rc as (
    {{ bronze_append('openf1', 'race_control') }}
)
select session_key, {{ utc_ts('date') }} as ts, driver_number, lap_number, category, flag, scope,
       sector, message, _fetched_at
from rc
