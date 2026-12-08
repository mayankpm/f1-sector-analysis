{{ config(materialized='incremental', unique_key='session_id', incremental_strategy='delete+insert',
          pre_hook="{{ delete_changed_sessions(ref('int_result_versions')) }}") }}

-- One row per driver and classified session (race, sprint, qualifying), from Jolpica. A
-- classification re-published after the event (a post-race penalty) lands in bronze as a new
-- snapshot file, which moves the session's version, so that session alone is rebuilt here.
with results as (
    select *, _fetched_at as _version
    from {{ ref('stg_jolpica__results') }}
    {{ changed_sessions(ref('int_result_versions')) }}
)
select
    s.session_key,
    d.driver_key,
    {{ surrogate_key(['r.team_id']) }} as team_key,
    seat.driver_team_key,
    r.session_id,
    r.position,
    r.position_text,
    r.status,
    r.points,
    r.grid,
    r.laps as laps_completed,
    r.race_time_s,
    r.fastest_lap_s,
    r.fastest_lap_rank,
    r.q1_s,
    r.q2_s,
    r.q3_s,
    least(r.q1_s, r.q2_s, r.q3_s) as official_best_s,
    r._version,
    current_timestamp as _loaded_at
from results as r
join {{ ref('dim_session') }} as s using (session_id)
join {{ ref('dim_driver') }} as d using (driver_id)
left join {{ ref('dim_driver_team') }} as seat
    on seat.driver_id = r.driver_id
    and s.start_utc >= seat.valid_from and (seat.valid_to is null or s.start_utc < seat.valid_to)
