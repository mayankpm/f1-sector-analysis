-- Each driver's lap appears once per session: a re-landed session must replace, not add.
-- Ported from sql/tests.
select session_id, Driver, LapNumber, count(*) as copies
from {{ ref('stg_fastf1__laps') }}
group by all
having count(*) > 1
