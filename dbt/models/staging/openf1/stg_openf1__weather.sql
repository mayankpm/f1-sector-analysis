with weather as (
    {{ bronze_append('openf1', 'weather') }}
)
select session_key, {{ utc_ts('date') }} as ts, air_temperature, track_temperature, humidity,
       pressure, rainfall > 0 as rainfall, wind_speed, wind_direction, _fetched_at
from weather
