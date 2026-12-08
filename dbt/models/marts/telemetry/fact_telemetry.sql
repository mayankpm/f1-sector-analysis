{{ config(materialized='incremental', unique_key='session_id', incremental_strategy='delete+insert',
          pre_hook="{{ delete_changed_sessions(ref('int_telemetry_versions')) }}") }}

-- One row per telemetry sample (about 3.7 a second per car), aligned in time with two as-of
-- joins: each sample takes the car's latest position sample at or before it, and the lap that
-- had started by then (kept only if that lap had not yet ended). distance_m is the distance
-- covered in the lap so far, integrated from speed with the trapezoid rule.
{% set keys = changed_session_keys(ref('int_telemetry_versions')) %}
with car as (
    select * from {{ ref('stg_openf1__car_data') }} {{ session_filter('session', keys) }}
),
loc as (
    select * from {{ ref('stg_openf1__location') }} {{ session_filter('session', keys) }}
),
laps as (
    select session_key, driver_number, lap_number, date_start,
           date_start + to_microseconds(cast(lap_duration * 1e6 as bigint)) as date_end
    from {{ ref('stg_openf1__laps') }}
    where date_start is not null {{ session_filter('session_key', keys, 'and') }}
),
with_loc as (
    select c.*, l.x, l.y, l.z
    from car as c
    asof left join loc as l
        on c.session_key = l.session_key and c.driver_number = l.driver_number and c.ts >= l.ts
),
with_lap as (
    select w.*,
           case when w.ts < lp.date_end then lp.lap_number end as lap_number,
           case when w.ts < lp.date_end then lp.date_start end as lap_start
    from with_loc as w
    asof left join laps as lp
        on w.session_key = lp.session_key and w.driver_number = lp.driver_number and w.ts >= lp.date_start
),
stepped as (
    select *, lag(ts) over w as prev_ts, lag(speed) over w as prev_speed
    from with_lap
    window w as (partition by session_key, driver_number, lap_number order by ts)
)
select
    v.session_id,
    ds.session_key,
    dd.driver_key,
    s.session_key as openf1_session_key,
    s.driver_number,
    s.ts,
    s.lap_number,
    epoch(s.ts - s.lap_start) as lap_time_s,
    case when s.lap_number is not null then
        sum(case when s.prev_ts is null then s.speed / 3.6 * epoch(s.ts - s.lap_start)
                 else (s.speed + s.prev_speed) / 2 / 3.6 * epoch(s.ts - s.prev_ts) end)
            over (partition by s.session_key, s.driver_number, s.lap_number order by s.ts
                  rows between unbounded preceding and current row)
    end as distance_m,
    s.speed, s.throttle, s.brake, s.rpm, s.n_gear, s.drs, s.drs_open,
    s.x, s.y, s.z,
    v._version
from stepped as s
join {{ ref('int_telemetry_versions') }} as v using (session_key)
join {{ ref('dim_session') }} as ds using (session_id)
left join {{ ref('int_driver_xref') }} as x
    on x.source = 'openf1' and x.session_id = v.session_id and x.source_key = s.driver_number::varchar
left join {{ ref('dim_driver') }} as dd using (driver_id)
