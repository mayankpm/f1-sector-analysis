-- Entity resolution: every source's driver identifier, per session, mapped to one stable
-- driver_id (Jolpica's driverId, such as max_verstappen).
--
--   jolpica  driverId                 already the stable id
--   fastf1   abbreviation (VER)       FastF1's classification carries the Jolpica id itself
--   openf1   car number (1)           matched on the car number at that race weekend in
--                                     Jolpica's classification, then by acronym in the season
--
-- Car numbers and acronyms are not stable keys: Verstappen raced as 33 until 2021 and as 1
-- since, numbers are reused after a driver leaves, and a reserve can take a regular driver's
-- car. So the number is resolved per weekend, never per season, and every match records how it
-- was made and whether the acronyms of the two sources agree.
with jolpica as (
    select distinct session_id, year, round, driver_id, driver_code, car_number
    from {{ ref('stg_jolpica__results') }}
),
weekend_numbers as (
    select distinct year, round, car_number, driver_id, driver_code from jolpica
),
season_codes as (
    -- Fallback for a car not classified that weekend; a code is unique within a season.
    select year, driver_code, any_value(driver_id) as driver_id
    from jolpica
    group by year, driver_code
    having count(distinct driver_id) = 1
),
fastf1 as (
    select session_id, Year as year, round, Driver as abbreviation, driver_id from {{ ref('stg_fastf1__results') }}
),
openf1 as (
    select session_id, year, round, driver_number, name_acronym from {{ ref('stg_openf1__drivers') }}
)
select session_id, year, round, 'jolpica' as source, driver_id as source_key, driver_id,
       'identity' as match_method, driver_code as source_acronym, driver_code as jolpica_code
from jolpica
union all
select f.session_id, f.year, f.round, 'fastf1', f.abbreviation, f.driver_id,
       'fastf1_driver_id', f.abbreviation, w.driver_code
from fastf1 as f
left join (select distinct year, round, driver_id, driver_code from weekend_numbers) as w
    using (year, round, driver_id)
union all
select o.session_id, o.year, o.round, 'openf1', o.driver_number::varchar,
       coalesce(w.driver_id, c.driver_id),
       case when w.driver_id is not null then 'car_number_at_weekend'
            when c.driver_id is not null then 'acronym_in_season' end,
       o.name_acronym, coalesce(w.driver_code, c.driver_code)
from openf1 as o
left join weekend_numbers as w
    on w.year = o.year and w.round = o.round and w.car_number = o.driver_number
left join season_codes as c
    on c.year = o.year and c.driver_code = o.name_acronym and w.driver_id is null
