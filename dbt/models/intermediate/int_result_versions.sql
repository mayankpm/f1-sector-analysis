-- The input version of each classified session in Jolpica: the fetch time of its current
-- snapshot file. fact_result rebuilds a session when this moves.
select session_id, max(_fetched_at) as _version
from {{ ref('stg_jolpica__results') }}
group by session_id
