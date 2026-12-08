with stints as (
    {{ bronze_snapshot('openf1', 'stints') }}
)
select session_key, driver_number, stint_number, lap_start, lap_end, compound, tyre_age_at_start, _fetched_at
from stints
