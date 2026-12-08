{{ config(materialized='incremental', unique_key='session_id', incremental_strategy='delete+insert',
          pre_hook="{{ delete_changed_sessions(ref('int_laps_cleaned')) }}") }}

-- One row per lap: keys to the session, driver, team and the driver's seat at the time, and the
-- lap's measurements and cleaning outcome. Sector times are in fact_lap_sector.
with laps as (
    select * from {{ ref('int_laps_cleaned') }}
    {{ changed_sessions(ref('int_laps_cleaned')) }}
),
xref as (
    select session_id, source_key, driver_id from {{ ref('int_driver_xref') }} where source = 'fastf1'
)
select
    l.lap_key,
    s.session_key,
    s.event_key,
    d.driver_key,
    seat.team_key,
    seat.driver_team_key,
    l.session_id,
    l.LapNumber as lap_number,
    l.Stint as stint,
    l.Compound as compound,
    l.TyreLife as tyre_life,
    l.LapTime as lap_time,
    l.TrackStatus as track_status,
    l.Deleted as is_deleted,
    l.InPit as in_pit,
    l.ExcludeReason as exclude_reason,
    l.Included as included,
    nullif(l.Imputed, '') as imputed_column,
    l._version,
    current_timestamp as _loaded_at
from laps as l
join {{ ref('dim_session') }} as s using (session_id)
left join xref as x on x.session_id = l.session_id and x.source_key = l.Driver
left join {{ ref('dim_driver') }} as d on d.driver_id = x.driver_id
left join {{ ref('dim_driver_team') }} as seat
    on seat.driver_id = x.driver_id
    and s.start_utc >= seat.valid_from and (seat.valid_to is null or s.start_utc < seat.valid_to)
