-- One row per driver and round they took part in: their team and car number that weekend,
-- from Jolpica's classification (race first, then sprint, then qualifying, for a driver who
-- was classified in only some sessions).
select
    year, round, driver_id,
    arg_min(team_id, case session_code when 'R' then 1 when 'S' then 2 else 3 end) as team_id,
    arg_min(car_number, case session_code when 'R' then 1 when 'S' then 2 else 3 end) as car_number,
    year * 100 + round as round_seq
from {{ ref('stg_jolpica__results') }}
group by year, round, driver_id
