-- The input version of each session: the latest fetch of any laps or classification file
-- for it. The incremental models rebuild a session when this moves.
select session_id, max(_fetched_at) as _version
from (
    select session_id, _fetched_at from {{ ref('stg_fastf1__laps') }}
    union all
    select session_id, _fetched_at from {{ ref('stg_fastf1__results') }}
)
group by session_id
