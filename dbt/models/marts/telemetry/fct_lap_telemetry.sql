{{ config(materialized='incremental', unique_key='session_id', incremental_strategy='delete+insert',
          pre_hook="{{ delete_changed_sessions(ref('int_telemetry_versions')) }}") }}

-- One row per lap with telemetry: speed, throttle, braking and DRS features. Shares are
-- time-weighted (each sample counts for the time since the previous one), since samples are
-- not evenly spaced. A braking point is where the brake goes on, as distance into the lap.
with samples as (
    select *,
           epoch(ts - lag(ts) over w) as dt,
           lag(brake) over w as prev_brake,
           lag(drs_open) over w as prev_drs,
           lag(n_gear) over w as prev_gear
    from {{ ref('fact_telemetry') }}
    where lap_number is not null
    {%- if is_incremental() %}
      and session_id in ({{ _changed(ref('int_telemetry_versions')) }})
    {%- endif %}
    window w as (partition by session_id, driver_number, lap_number order by ts)
),
features as (
    select
        session_id, session_key, driver_key, driver_number, lap_number, max(_version) as _version,
        count(*) as samples,
        max(distance_m) as lap_distance_m,
        max(speed) as top_speed_kmh,
        min(speed) as min_speed_kmh,
        sum(dt * speed) / sum(dt) as mean_speed_kmh,
        sum(dt) filter (throttle >= 98) / sum(dt) as full_throttle_share,
        sum(dt) filter (brake) / sum(dt) as braking_share,
        count(*) filter (brake and not coalesce(prev_brake, false)) as braking_zones,
        list(round(distance_m)::integer order by ts) filter (brake and not coalesce(prev_brake, false)) as braking_points_m,
        sum(dt) filter (drs_open) / sum(dt) as drs_open_share,
        count(*) filter (drs_open and not coalesce(prev_drs, false)) as drs_activations,
        coalesce(sum(dt * speed / 3.6) filter (drs_open), 0) as drs_distance_m,
        count(*) filter (n_gear <> prev_gear) as gear_changes
    from samples
    group by session_id, session_key, driver_key, driver_number, lap_number
)
select f.*, l.lap_key, l.included
from features as f
left join {{ ref('fact_lap') }} as l
    on l.session_id = f.session_id and l.driver_key = f.driver_key and l.lap_number = f.lap_number
