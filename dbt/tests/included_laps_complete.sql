-- A lap used for pace has every time, and its sectors add up to its lap time. Ported from sql/tests.
select lap_key, Event, Session, Driver, LapNumber, S1, S2, S3, LapTime
from {{ ref('int_laps_cleaned') }}
where Included
  and (S1 is null or S2 is null or S3 is null or LapTime is null or abs(S1 + S2 + S3 - LapTime) > 0.1)
