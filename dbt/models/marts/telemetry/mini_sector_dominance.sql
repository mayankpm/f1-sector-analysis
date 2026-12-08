-- Per session and mini-sector: the driver with the fastest time through it on any clean lap,
-- and where it is on track, for a track dominance map.
with clean as (
    select m.*
    from {{ ref('fct_mini_sectors') }} as m
    join {{ ref('fct_lap_telemetry') }} as t using (session_id, driver_number, lap_number)
    where t.included and m.time_s > 0
)
select
    c.session_id,
    c.mini_sector,
    arg_min(c.driver_key, c.time_s) as fastest_driver_key,
    arg_min(d.abbreviation, c.time_s) as fastest_driver,
    min(c.time_s) as best_time_s,
    arg_min(c.x, c.time_s) as x,
    arg_min(c.y, c.time_s) as y
from clean as c
join {{ ref('dim_driver') }} as d using (driver_key)
group by c.session_id, c.mini_sector
