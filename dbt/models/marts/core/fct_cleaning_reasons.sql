{{ config(materialized='incremental', unique_key='session_id', incremental_strategy='delete+insert',
          pre_hook="{{ delete_changed_sessions(ref('int_laps_cleaned')) }}") }}

-- One row per session and exclusion reason ('included' for laps used): the laps each rule
-- removed. Summing Laps over a session gives its lap count. Half of the old cleaning_log,
-- which mixed these counts with imputation counts in one column.
select
    session_id, max(_version) as _version, Year, Event, Session,
    case when ExcludeReason = '' then 'included' else ExcludeReason end as Reason,
    count(*) as Laps
from {{ ref('int_laps_cleaned') }}
{{ changed_sessions(ref('int_laps_cleaned')) }}
group by session_id, Year, Event, Session, Reason
