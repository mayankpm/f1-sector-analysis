-- One row per telemetry sample: about 3.7 a second per car. DRS 10, 12 and 14 mean open.
-- session is the partition key (equal to session_key): filtering on it prunes files.
select
    session,
    session_key,
    driver_number,
    {{ utc_ts('date') }} as ts,
    speed,
    throttle,
    brake > 0 as brake,
    rpm,
    n_gear,
    drs,
    drs in (10, 12, 14) as drs_open
from {{ source('openf1_telemetry', 'car_data') }}
