-- Impossible values: a best sector slower than the median, or a theoretical best slower than
-- the best lap it is built from. Ported from sql/tests.
select 'sector_summary' as tbl, Event, Session, Driver, Sector as detail
from {{ ref('sector_summary') }}
where Best > Median or DeltaBest < 0
union all
select 'driver_summary', Event, Session, Driver, 'theoretical best > best lap'
from {{ ref('driver_summary') }}
where TheoreticalBest > BestLap + 1e-9
