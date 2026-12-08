-- The input version of each session's telemetry: the latest fetch of any car_data, location
-- or laps file for it, read from the manifest rather than the 60M rows themselves.
select s.session_id, s.session_key, max(m.fetched_at) as _version
from {{ source('bronze_meta', 'files') }} as m
join {{ ref('stg_openf1__sessions') }} as s on s.session_key::varchar = m.session
where m.source = 'openf1' and m.endpoint in ('car_data', 'location', 'laps')
group by all
