-- One official result per driver and session. Ported from sql/tests.
select session_id, Driver, count(*) as copies
from {{ ref('stg_fastf1__results') }}
group by all
having count(*) > 1
