{{ config(materialized='incremental', unique_key='session_id', incremental_strategy='delete+insert',
          pre_hook="{{ delete_changed_sessions(ref('int_session_versions')) }}") }}

-- One row per lap, tagged with the first exclusion rule it breaks. Nothing is dropped;
-- ExcludeReason is '' for laps used in the pace comparisons. Port of sql/02_clean.sql;
-- mirrors clean.clean_laps. Every rule is local to one session, so sessions rebuild independently.
with laps as (
    select l.*, v._version
    from {{ ref('int_laps_imputed') }} as l
    join {{ ref('int_session_versions') }} as v using (session_id)
    {{ changed_sessions(ref('int_session_versions')) }}
),
row_rules as (
    -- Rules that need only the lap itself (and the official classification), in priority order.
    select
        l.*,
        case
            when l.Deleted then 'deleted'
            when l.Session in ('Q', 'SQ') and l.LapTime < c.OfficialBest - 0.0005 then 'not_counted'
            when l.InPit then 'pit_in_out'
            when regexp_matches(l.TrackStatus, '[24567]') then 'track_status'
            when l.Session in ('R', 'S') and l.LapNumber = 1 then 'standing_start'
            when l.S1 is null or l.S2 is null or l.S3 is null or l.LapTime is null then 'missing_timing'
            when abs(l.S1 + l.S2 + l.S3 - l.LapTime) > 0.1 then 'timing_mismatch'
            else ''
        end as reason
    from laps as l
    left join {{ ref('stg_fastf1__results') }} as c using (session_id, Driver)
),
slow as (
    -- 107% rule: against the driver's own best lap among the laps still clean.
    select
        * exclude (reason),
        case
            when reason = '' and LapTime > {{ var('slow_factor') }} * min(case when reason = '' then LapTime end)
                over (partition by session_id, Driver)
            then 'slow_lap'
            else reason
        end as reason
    from row_rules
),
candidates as (
    -- Outliers are scored per stint; stints under 5 laps fall back to the whole session (-1).
    select
        *,
        case
            when count(*) over (partition by session_id, Driver, Stint) >= 5 then coalesce(Stint, -1)
            else -1
        end as grp
    from slow
    where reason = ''
),
centred as (
    select
        *,
        median(S1) over g as m1,
        median(S2) over g as m2,
        median(S3) over g as m3,
        count(*) over g as n
    from candidates
    window g as (partition by session_id, Driver, grp)
),
spread as (
    -- MAD: the median distance from the median, floored at 0.05 s.
    select
        *,
        greatest(median(abs(S1 - m1)) over g, 0.05) as d1,
        greatest(median(abs(S2 - m2)) over g, 0.05) as d2,
        greatest(median(abs(S3 - m3)) over g, 0.05) as d3
    from centred
    window g as (partition by session_id, Driver, grp)
),
outliers as (
    -- Robust z score, slow side only. Groups under 3 laps are never flagged.
    select lap_key
    from spread
    where n >= 3 and (
        0.6745 * (S1 - m1) / d1 > {{ var('outlier_z') }}
        or 0.6745 * (S2 - m2) / d2 > {{ var('outlier_z') }}
        or 0.6745 * (S3 - m3) / d3 > {{ var('outlier_z') }}
    )
)
select
    s.* exclude (reason),
    case when o.lap_key is not null then 'sector_outlier' else s.reason end as ExcludeReason,
    o.lap_key is null and s.reason = '' as Included,
    current_timestamp as _loaded_at
from slow as s
left join outliers as o using (lap_key)
