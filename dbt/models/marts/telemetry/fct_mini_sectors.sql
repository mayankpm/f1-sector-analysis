{{ config(materialized='incremental', unique_key='session_id', incremental_strategy='delete+insert',
          pre_hook="{{ delete_changed_sessions(ref('int_telemetry_versions')) }}") }}

{% set n = 25 %}
-- One row per lap and mini-sector: the lap cut into {{ n }} pieces of equal distance. Distance is
-- normalised by each lap's own length, so boundary k sits at the same point of the track on
-- every lap. The time a car crosses a boundary is interpolated between the samples either side
-- of it (found with an as-of join on distance), so mini-sector times are not limited to the
-- ~0.27 s spacing of the samples. Also carries the mean x, y of each mini-sector, for maps.
with samples as (
    select session_id, session_key, driver_key, driver_number, lap_number, ts, x, y, _version,
           distance_m / max(distance_m) over (partition by session_id, driver_number, lap_number) as frac
    from {{ ref('fact_telemetry') }}
    where lap_number is not null
    {%- if is_incremental() %}
      and session_id in ({{ _changed(ref('int_telemetry_versions')) }})
    {%- endif %}
),
stepped as (
    select *, lead(ts) over w as next_ts, lead(frac) over w as next_frac
    from samples
    window w as (partition by session_id, driver_number, lap_number order by ts)
),
laps as (
    select s.session_id, any_value(s.session_key) as session_key, any_value(s.driver_key) as driver_key,
           s.driver_number, s.lap_number, max(s._version) as _version,
           epoch(any_value(o.date_start)) as t_start,
           epoch(any_value(o.date_start)) + any_value(o.lap_duration) as t_end
    from samples as s
    join {{ ref('stg_openf1__laps') }} as o using (session_id, driver_number, lap_number)
    group by s.session_id, s.driver_number, s.lap_number
),
boundaries as (
    select l.session_id, l.driver_number, l.lap_number, b.k, b.k / {{ n }}.0 as frac_at
    from laps as l
    cross join (select range as k from range(1, {{ n }})) as b
),
crossings as (
    -- The last sample at or before each boundary, and the one after it.
    select b.session_id, b.driver_number, b.lap_number, b.k,
           epoch(s.ts) + (b.frac_at - s.frac) / nullif(s.next_frac - s.frac, 0) * epoch(s.next_ts - s.ts) as t_cross
    from boundaries as b
    asof join stepped as s
        on b.session_id = s.session_id and b.driver_number = s.driver_number
        and b.lap_number = s.lap_number and b.frac_at >= s.frac
),
edges as (
    select session_id, driver_number, lap_number, k, t_cross from crossings
    union all select session_id, driver_number, lap_number, 0, t_start from laps
    union all select session_id, driver_number, lap_number, {{ n }}, t_end from laps
),
timed as (
    select session_id, driver_number, lap_number, k as mini_sector,
           t_cross - lag(t_cross) over (partition by session_id, driver_number, lap_number order by k) as time_s
    from edges
),
positions as (
    select session_id, driver_number, lap_number,
           least({{ n }}, floor(frac * {{ n }})::integer + 1) as mini_sector,
           avg(x) as x, avg(y) as y
    from samples
    group by all
)
select l.session_id, l.session_key, l.driver_key, l.driver_number, l.lap_number, t.mini_sector,
       t.time_s, p.x, p.y, l._version
from timed as t
join laps as l using (session_id, driver_number, lap_number)
left join positions as p using (session_id, driver_number, lap_number, mini_sector)
where t.mini_sector >= 1
