-- Type 2 slowly changing dimension: each driver's seat over time, from the dbt snapshot. A
-- new row starts whenever the driver's team, car number or racing status changes; valid_to is
-- null on the current row. A lap or result joins to the row valid when its session started.
select
    dbt_scd_id as driver_team_key,
    {{ surrogate_key(['driver_id']) }} as driver_key,
    {{ surrogate_key(['team_id']) }} as team_key,
    driver_id,
    team_id,
    car_number,
    status,
    dbt_valid_from as valid_from,
    dbt_valid_to as valid_to,
    dbt_valid_to is null as is_current
from {{ ref('snap_driver_team') }}
