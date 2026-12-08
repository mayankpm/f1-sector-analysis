-- Cleaning tags laps but never drops them: every landed lap reaches int_laps_cleaned.
-- Ported from sql/tests, now checked against bronze instead of raw.laps.
select r.session_id, r.laps as bronze_laps, c.laps as clean_laps
from (select session_id, count(*) as laps from {{ ref('stg_fastf1__laps') }} group by all) as r
full join (select session_id, count(*) as laps from {{ ref('int_laps_cleaned') }} group by all) as c
    using (session_id)
where r.laps is distinct from c.laps
