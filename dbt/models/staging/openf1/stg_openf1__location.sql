-- One row per position sample: the car's x, y, z on track, about 3.7 a second per car.
-- session is the partition key (equal to session_key): filtering on it prunes files.
select session, session_key, driver_number, {{ utc_ts('date') }} as ts, x, y, z
from {{ source('openf1_telemetry', 'location') }}
